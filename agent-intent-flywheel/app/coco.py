"""Cortex Code as a read-only reviewer that proposes agent improvements, and as the expected-answer drafter.

Two backends (FLYWHEEL_COCO_BACKEND, default "cloud"):
  cloud  The Snowflake-hosted Coding Agent (SNOWFLAKE.CORTEX.AGENT_RUN with the code_toolset_all tool): Cortex Code's
         sandbox runs inside Snowflake, called over the app's own Snowflake connection. No local CLI, so it works the
         same locally, in Docker and in Snowflake App Runtime. Its SQL tool is read-only (SELECT / SHOW).
  cli    The local Cortex Code CLI through snowflake-cortex-agent-sdk (needs `cortex` on PATH and a named connection).


One session per request: the server hands it an evidence pack (current agent instructions and tools, failing eval
answers with judge reasons, weak concepts) and Cortex Code can query Snowflake read-only (SELECT / SHOW / DESCRIBE,
e.g. GET_DDL of the semantic view, the failing traces). It returns structured suggestions (output_format = JSON
schema): exact find -> replace edits to the instruction text or to the semantic view DDL. Nothing is applied here.
"""
import asyncio
import os
import re
import tempfile

import rosql
import settings

import json
import shutil

# set by the server at startup: () -> snowflake.connector connection (used by the cloud backend)
connect = None


SCHEMA = {
    "type": "object",
    "required": ["summary", "suggestions"],
    "properties": {
        "summary": {"type": "string", "description": "Two or three sentences: the main failure patterns found."},
        "suggestions": {"type": "array", "items": {
            "type": "object",
            "required": ["kind", "title", "target", "rationale", "expected_impact", "evidence_question_ids", "risk_to_passing"],
            "properties": {
                "kind": {"type": "string", "enum": ["instructions", "semantic_view"]},
                "title": {"type": "string", "description": "Short imperative title, under 80 characters."},
                "target": {"type": "string", "description": "instructions: 'orchestration' or 'response'. semantic_view: the view's DB.SCHEMA.NAME."},
                "rationale": {"type": "string", "description": "What fails today and why this change fixes it, citing the evidence."},
                "expected_impact": {"type": "string", "description": "Which questions / concepts should improve, and any risk."},
                "evidence_question_ids": {"type": "array", "items": {"type": "string"}},
                "evidence_request_ids": {"type": "array", "items": {"type": "string"}},
                "instruction_edits": {"type": "array", "description": "kind=instructions only: exact edits to the current instruction text.", "items": {
                    "type": "object", "required": ["find", "replace"],
                    "properties": {"find": {"type": "string", "description": "Exact substring of the current instruction text; must occur exactly once. To add a rule, find a short anchor line and replace it with the anchor plus the new rule."},
                                   "replace": {"type": "string"}, "why": {"type": "string"}}}},
                "risk_to_passing": {"type": "string", "description": "Which PASSING questions this change could alter, and why it should not break them."},
                "sv_edits": {"type": "array", "description": "kind=semantic_view only: exact edits to GET_DDL output.", "items": {
                    "type": "object", "required": ["find", "replace"],
                    "properties": {"find": {"type": "string", "description": "Exact substring of the current DDL; must occur exactly once."},
                                   "replace": {"type": "string"}, "why": {"type": "string"}}}},
            }}},
    },
}

SYSTEM = """You are reviewing a Snowflake Cortex Agent for an evaluation flywheel. You PROPOSE changes; you never apply them.
Only read-only SQL is allowed (SELECT, SHOW, DESCRIBE, GET_DDL). Any write is refused.

First rule: do not break what works. You are given PASSING answers with the SQL that produced them. They encode the
conventions the expected answers rely on (for example how an "as of <date>" window is applied, which records count as
active, how duplicates are removed). A change that alters how those questions are answered is a regression, even if it
fixes failing ones. Before proposing a change, check it against the passing answers and say in risk_to_passing which
of them it could affect. If a failure contradicts the passing conventions, it is more likely an agent mistake to steer
than a convention to change.

Make the smallest change that fixes a pattern:
1. instructions: exact find -> replace edits on the CURRENT orchestration or response instruction text (instruction_edits).
   Never rewrite the whole text. Add or tighten a rule; do not remove or reword rules unless the evidence shows they cause
   failures. Each find must be copied verbatim from the current text and occur exactly once.
2. semantic_view: exact find -> replace edits on GET_DDL output (sv_edits): synonyms, descriptions/comments, a missing
   metric or dimension, a verified query, a filter that encodes a business rule. Fetch it with
   SELECT GET_DDL('SEMANTIC_VIEW', '<fqn>'). Each find verbatim and exactly once. Keep the DDL valid. Do not rename the view.
   Descriptions steer how the agent writes SQL: do not add wording that changes date or status logic the passing answers use.
Use the experiments already run: a change that fixed questions on one concept but broke others (e.g. better search on one
concept, worse status filtering on another) should come back narrower, scoped to where it helped; say which experiment
you build on in the rationale.
Ground every suggestion in the evidence: cite eval question ids (and request ids when you inspected a trace).
Prefer 2-5 sharp, independent suggestions over many vague ones, so each can be tested on its own."""



def _guard(log):
    from snowflake.cortex.agents.cortexcode import PermissionResultAllow, PermissionResultDeny

    async def can_use(name, inp, ctx):
        n = name.lower()
        if n in ("sql", "sql_execute"):
            sql = str(inp.get("resource") or inp.get("sql") or inp.get("query") or "")
            single = sql.strip().rstrip(";")
            why = rosql.check(single)
            if not why:
                log(f"SQL {single[:140]}")
                return PermissionResultAllow()
            log(f"refused SQL ({why}): {single[:100]}")
            return PermissionResultDeny(message=f"Read-only session: {why}. One SELECT / SHOW / DESCRIBE / GET_DDL statement at a time.")
        if n in ("read", "grep", "glob"):
            return PermissionResultAllow()
        return PermissionResultDeny(message=f"{name} is not available in this review session; use read-only SQL.")
    return can_use


async def _run(prompt, connection, log, max_turns, schema=None, system=None):
    from snowflake.cortex.agents.cortexcode import CortexCodeAgentOptions, ResultMessage, ToolUseBlock, AssistantMessage, query
    out = {"structured": None, "session_id": None, "cost_usd": None, "turns": None, "error": None}
    with tempfile.TemporaryDirectory(prefix="flywheel_coco_") as cwd:
        opts = CortexCodeAgentOptions(connection=connection, cwd=cwd, can_use_tool=_guard(log), append_system_prompt=system or SYSTEM,
                                      output_format={"type": "json_schema", "schema": schema or SCHEMA}, setting_sources=[], no_mcp=True,
                                      max_turns=max_turns)
        async for m in query(prompt=prompt, options=opts):
            if isinstance(m, AssistantMessage):
                for b in m.content:
                    if isinstance(b, ToolUseBlock):
                        log(f"tool {b.name}")
            elif isinstance(m, ResultMessage):
                out.update(structured=getattr(m, "structured_output", None), session_id=m.session_id,
                           cost_usd=getattr(m, "total_cost_usd", None), turns=m.num_turns,
                           error=(m.result if m.is_error else None))
    return out


def backend():
    b = (os.environ.get("FLYWHEEL_COCO_BACKEND") or "cloud").lower()
    if b == "cli" and not (shutil.which("cortex") or os.environ.get("CORTEX_CODE_CLI_PATH")):
        return "cloud"   # no local CLI (Docker, Snowflake App Runtime): Cortex Code runs in Snowflake instead
    return b


def suggest(prompt, connection=None, log=print, max_turns=40, schema=None, system=None):
    """One read-only Cortex Code session; returns {structured, session_id, cost_usd, turns, error}.
    Default task: agent improvement suggestions (SCHEMA / SYSTEM); pass schema + system for another task."""
    if backend() == "cloud":
        return _run_cloud(prompt, log, schema or SCHEMA, system or SYSTEM)
    return asyncio.run(_run(prompt, connection or os.environ["SNOWFLAKE_CONNECTION"], log, max_turns, schema, system))


# ------------------------------------------------------------------ cloud backend (Snowflake-hosted Coding Agent)
CLOUD_MODEL = os.environ.get("FLYWHEEL_COCO_MODEL") or settings.DEFAULT_MODEL
JSON_TAIL = ("\n\nWhen you are done, end your reply with exactly one fenced ```json block that matches this JSON schema "
             "and put nothing after it:\n")


def _final_json(text):
    """The last fenced ```json block in the reply (or the whole reply when it is bare JSON)."""
    blocks = re.findall(r"```json\s*(\{.*?\})\s*```", text or "", re.S)
    for b in reversed(blocks or [text or ""]):
        try:
            return json.loads(b)
        except Exception:  # noqa: BLE001
            continue
    return None


def _agent_run(cx, body):
    r = cx.cursor().execute("SELECT SNOWFLAKE.CORTEX.AGENT_RUN(%s, TRUE)", (json.dumps(body),)).fetchone()[0]
    return json.loads(r) if isinstance(r, str) else r


def _run_cloud(prompt, log, schema, system):
    """One Coding Agent run; returns the same shape as the CLI backend. Every SQL the agent runs is logged."""
    out = {"structured": None, "session_id": None, "cost_usd": None, "turns": None, "error": None, "backend": "cloud"}
    if connect is None:
        out["error"] = "cloud Cortex Code needs coco.connect (set by the server)"
        return out
    missing = [k for k in schema.get("required", [])]
    body = {"models": {"orchestration": CLOUD_MODEL}, "thinking_effort": "medium",
            "instructions": {"system": system + "\nUse only the SQL tool against Snowflake; do not write files or call the web."},
            "messages": [{"role": "user", "content": [{"type": "text", "text": prompt + JSON_TAIL + json.dumps(schema)}]}],
            "tools": [{"tool_spec": {"type": "code_toolset_all", "name": "code_toolset_all"}}],
            "tool_resources": {"code_toolset_all": {"permission_policy": {"type": "always_allow"},
                                                    "disabled_skills": ["dashboard", "streamlit"]}}}
    cx = connect()
    try:
        log("Cortex Code (in Snowflake): working")
        turns = 0
        for attempt in range(2):
            o = _agent_run(cx, body)
            md = o.get("metadata") or {}
            out["session_id"] = md.get("thread_id")
            text = ""
            for blk in o.get("content") or []:
                if blk.get("type") == "tool_use":
                    turns += 1
                    tu = blk.get("tool_use") or {}
                    sql = ((tu.get("input") or {}).get("query") or (tu.get("input") or {}).get("sql")
                           or ((tu.get("classification") or {}).get("sql") or {}).get("statements", [{}])[0].get("statement"))
                    log(f"SQL {str(sql)[:140]}" if sql else f"tool {tu.get('name')}")
                elif blk.get("type") == "text":
                    text = blk.get("text") or text
            d = _final_json(text)
            if isinstance(d, dict) and all(k in d for k in missing):
                out["structured"] = d
                break
            if attempt == 0 and md.get("thread_id"):   # same thread: ask once more for the JSON only
                log("asking for the structured result")
                body = {**body, "thread_id": md["thread_id"], "parent_message_id": md.get("assistant_message_id"),
                        "messages": [{"role": "user", "content": [{"type": "text", "text":
                                      "Return only the final fenced ```json block that matches the schema I gave you."}]}]}
            else:
                out["error"] = "Cortex Code did not return the structured result" + (f": {text[-300:]}" if text else "")
        out["turns"] = turns
    except Exception as e:  # noqa: BLE001
        out["error"] = f"Cortex Code (in Snowflake) failed: {str(e).splitlines()[0][:400]}"
    finally:
        try:
            cx.close()
        except Exception:  # noqa: BLE001
            pass
    return out


# ------------------------------------------------------------------ expected answers for eval questions
DRAFT_SCHEMA = {
    "type": "object",
    "required": ["question", "answerable", "sql", "ground_truth_output", "expected_tools", "checked"],
    "properties": {
        "question": {"type": "string", "description": "The question as it will be asked in the eval set, relative dates made absolute."},
        "answerable": {"type": "boolean", "description": "false when the agent should decline (out of scope, not modeled)."},
        "decline_reason": {"type": "string"},
        "sql": {"type": "string", "description": "The final single read-only SELECT whose result IS the expected answer ('' when declining)."},
        "ground_truth_output": {"type": "string", "description": "Expected answer with the exact values from the final query, the governed definition used, and what a wrong answer looks like."},
        "expected_tools": {"type": "array", "items": {"type": "string"}, "description": "Tool names the agent should call, in order ([] to decline)."},
        "checked": {"type": "array", "items": {"type": "string"}, "description": "What you verified: queries tried, row counts, distinct values, cross-checks."},
        "caveats": {"type": "string", "description": "Anything a reviewer should double-check (ambiguity, assumptions)."},
    },
}

DRAFT_SYSTEM = """You write the expected answer for one evaluation question about a Snowflake Cortex Agent. Only read-only SQL is
allowed (SELECT, SHOW, DESCRIBE); writes are refused. Work like a careful analyst:
- Read the semantic view (SELECT GET_DDL('SEMANTIC_VIEW', '<fqn>') or DESCRIBE SEMANTIC VIEW) and the business rules first.
- Write the query that answers the question the governed way, preferably SELECT * FROM SEMANTIC_VIEW(...); run it.
  If it errors, read the error, inspect the objects, and fix it. Never guess values.
- Check the result: sensible row counts, distinct values of the filters you used, a second query that cross-checks the total.
- The final SQL must return the answer values themselves (an aggregate or a short top-N), not raw rows to count.
- Apply as-of dates and business rules exactly as the instructions and rules say. If the agent's production answer differs,
  your query, not the agent, defines the expected answer.
- If the question is out of scope or asks for data that is not modeled, set answerable=false, give decline_reason, sql=''.
Return the structured result only when the final query has run successfully (or the question should be declined)."""



def apply_sv_edits(ddl, edits):
    """Apply exact find -> replace edits; each find must occur exactly once. Returns (new_text, problems).
    Used for semantic-view DDL and for instruction text."""
    problems = []
    for i, e in enumerate(edits or []):
        f, r = e.get("find") or "", e.get("replace") or ""
        n = ddl.count(f) if f else 0
        if n == 0 and '""' in f:  # CSV-style doubled quotes in the model's copy of the DDL
            f, r = f.replace('""', '"'), r.replace('""', '"')
            n = ddl.count(f)
            if n == 1:
                e["find"], e["replace"] = f, r
        if n != 1:
            problems.append(f"edit {i + 1}: text to replace found {n} times (must be exactly once)")
            continue
        ddl = ddl.replace(f, r, 1)
    return ddl, problems
