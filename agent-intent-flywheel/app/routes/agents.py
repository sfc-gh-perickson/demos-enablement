"""Background jobs, agents (add / setup check), trace scope and the overview page."""
import json
import re

from fastapi import HTTPException
from pydantic import BaseModel

import settings
import sim
from common import (Routes, A, AGENT_FQN, DB, FW, SCHEMA, ENV, JOBS, REQ_MEMO, SCOPES, background, default_agent, in_scope_error,
                    install_scope, jv, q, q1, qs, registered_agents, scope_label, trace_scope)

router = Routes()


@router.get("/api/jobs/{job_id}")
def job(job_id: str):
    j = sim.JOBS.get(job_id) or JOBS.get(job_id)
    if not j:
        raise HTTPException(404, "unknown job")
    return j


# ------------------------------------------------------------------ install
@router.get("/api/install")
def install():
    """The flywheel schema this app serves and the agents it may cover (scope: a database, or one schema in it).
    `redacted`: production traces exist but none has question text, i.e. this role lacks READ UNREDACTED AI OBSERVABILITY
    EVENTS TABLE (eval-run traces keep their text; the app runs as its owner role without secondary roles)."""
    sc = install_scope()
    try:
        t = q1(f"""SELECT COUNT(*) AS N, COUNT(QUESTION) AS WITH_Q, CURRENT_ROLE() AS ROLE FROM {FW}.V_TRACES
                   WHERE RUN_NAME IS NULL""") or {}
        redacted = bool(t.get("N")) and not t.get("WITH_Q")
    except Exception:  # noqa: BLE001  (not deployed yet / no agent)
        t, redacted = {}, False
    return {"db": DB, "schema": SCHEMA, "scope": sc, "label": scope_label(sc), "redacted": redacted, "role": t.get("ROLE")}


@router.get("/api/install/agents")
def install_agents():
    """Cortex Agents inside the install's scope that are not registered yet (read-only SHOW AGENTS)."""
    sc = install_scope()
    where = f'SCHEMA "{sc["db"]}"."{sc["schema"]}"' if sc.get("schema") else f'DATABASE "{sc["db"]}"'
    try:
        rows = q(f"SHOW AGENTS IN {where}")
    except Exception as e:  # noqa: BLE001  (no privilege on the database / schema: offer nothing)
        return {"scope": sc, "agents": [], "error": str(e).splitlines()[0][:200]}
    have = registered_agents()
    found = sorted(f'{r.get("database_name")}.{r.get("schema_name")}.{r.get("name")}'.upper() for r in rows)
    return {"scope": sc, "agents": [a for a in found if AGENT_FQN.match(a) and a not in have and not in_scope_error(a, sc)]}


def check_scope(fqn):
    err = in_scope_error(fqn, install_scope())
    if err:
        raise HTTPException(400, err)


# ------------------------------------------------------------------ agents
@router.get("/api/agents")
def agents():
    rows = qs(f"SELECT AGENT_ID, DISPLAY_NAME, PROD_ALIAS, DEFAULT_VERSION, STATUS, BOOTSTRAPPED_AT "
              f"FROM {FW}.AGENTS ORDER BY AGENT_ID")
    return {"default": default_agent(), "agents": rows}


class AddAgent(BaseModel):
    fqn: str
    force_draft: bool = False
    build_eval_set: bool = True           # no eval set yet: generate questions + drafted answers as eval set v1
    n_generated: int | None = None
    models: dict | None = None            # {"judge_model": ..., "draft_model": ...}
    trace_scope: str = "all"              # all | eval | eval_set: which traces every step reads
    eval_table: str | None = None         # existing eval table (INPUT_QUERY, GROUND_TRUTH[, QUESTION_ID]) = eval set v1


ONBOARD_STEPS = [("bootstrap", "Read the agent and draft personas, rules and concepts"),
                 ("settings", "Apply settings"), ("judges", "Set up the default judges"),
                 ("loop_task", "Create the scheduled loop (suspended)"), ("link_runs", "Link existing Cortex evaluation runs"),
                 ("eval_set", "Build eval set v1"), ("first_loop", "Process existing traces")]


@router.post("/api/agents")
def add_agent(b: AddAgent):
    """Onboard an agent end to end (ONBOARD_AGENT, one step at a time so the UI can show progress)."""
    fqn = b.fqn.strip().upper()
    if not AGENT_FQN.match(fqn):
        raise HTTPException(400, "agent must be DATABASE.SCHEMA.AGENT_NAME")
    check_scope(fqn)   # ONBOARD_AGENT checks IN_SCOPE too; this gives the UI the message before a job starts
    opts = {"force_draft": b.force_draft, "build_eval_set": b.build_eval_set, "n_generated": b.n_generated, "models": b.models or {}, "warehouse": ENV.get("warehouse"),
            "trace_scope": b.trace_scope if b.trace_scope in SCOPES else "all",
            "eval_table": (b.eval_table or "").strip() or None}

    def work(job):
        done = {}
        for step, label in ONBOARD_STEPS:
            job["log"].append(label)
            job["step"] = step
            r = q1(f"CALL {FW}.ONBOARD_AGENT(%s, PARSE_JSON(%s), %s)", (fqn, json.dumps(opts), step))
            res = jv(next(iter(r.values()), {})) if r else {}
            done[step] = ((res or {}).get("steps") or {}).get(step) or {"status": "FAILED", "detail": res}
            job["steps"] = done
        registered_agents.cache_clear()
        return {"agent_id": fqn, "steps": done, "ok": all(v["status"] != "FAILED" for v in done.values())}
    return background("onboard", work, agent_id=fqn, steps={}, plan=[{"step": k, "label": v} for k, v in ONBOARD_STEPS])


@router.get("/api/setup-check")
def setup_check(fqn: str = None):
    """Read-only probes of what the flywheel needs (SETUP_CHECK), with a fix line for each failure."""
    f = (fqn or "").strip().upper() or None
    if f and not AGENT_FQN.match(f):
        raise HTTPException(400, "agent must be DATABASE.SCHEMA.AGENT_NAME")
    if f:
        check_scope(f)
    r = q1(f"CALL {FW}.SETUP_CHECK(%s)", (f,))
    return jv(next(iter(r.values()), {})) if r else {}


# ------------------------------------------------------------------ overview


class Scope(BaseModel):
    scope: str
    since: str | None = None


@router.get("/api/scope")
def scope_get(agent: str = None):
    return trace_scope(A(agent))


@router.post("/api/scope")
def scope_set(b: Scope, agent: str = None):
    a = A(agent)
    if b.scope not in SCOPES:
        raise HTTPException(400, f"scope must be one of {', '.join(SCOPES)}")
    since = (b.since or "").strip() or None
    if since and not re.fullmatch(r"\d{4}-\d{2}-\d{2}([ T]\d{2}:\d{2}(:\d{2})?)?", since):
        raise HTTPException(400, "since must be a date, e.g. 2026-11-25")
    for k, val in (("trace_scope", b.scope), ("trace_since", since)):
        settings.set_setting(q, a, k, val, "Trace scope (app)", db=FW)
    (REQ_MEMO.get() or {}).clear()   # trace_scope() below must see the new value
    # facts are copied from the views: rebuild them so every page agrees with the new scope
    job = background("scope_rebuild", lambda j: (q(f"CALL {FW}.REFRESH_BASE(%s, TRUE)", (a,)),
                                                 q(f"CALL {FW}.REFRESH(%s)", (a,)))[-1], agent=a)
    return {**trace_scope(a), "rebuild_job_id": job["job_id"]}


@router.get("/api/overview")
def overview(agent: str = None):
    a = A(agent)
    kpi = q1(f"""SELECT
        (SELECT COUNT(*) FROM {FW}.V_TRACES WHERE AGENT_ID = %(a)s) AS TRACES,
        (SELECT COUNT_IF(SOURCE = 'PROD') FROM {FW}.V_TRACES WHERE AGENT_ID = %(a)s) AS PROD_TRACES,
        (SELECT COUNT_IF(SOURCE = 'EVAL') FROM {FW}.V_TRACES WHERE AGENT_ID = %(a)s) AS EVAL_TRACES,
        (SELECT COUNT(*) FROM {FW}.V_FEEDBACK WHERE AGENT_ID = %(a)s) AS FEEDBACK,
        (SELECT COUNT_IF(NOT POSITIVE) FROM {FW}.V_FEEDBACK WHERE AGENT_ID = %(a)s) AS THUMBS_DOWN,
        (SELECT COUNT(*) FROM {FW}.V_REPHRASES WHERE AGENT_ID = %(a)s) AS REPHRASES,
        (SELECT COUNT(*) FROM {FW}.CONCEPTS WHERE AGENT_ID = %(a)s) AS CONCEPTS,
        (SELECT COUNT(*) FROM {FW}.SIM_RUNS WHERE AGENT_ID = %(a)s) AS SIM_TURNS""", {"a": a})
    for key, sql in {
        "MAPPED_TRACES": f"SELECT COUNT(DISTINCT SOURCE_ID) AS N FROM {FW}.CONCEPT_MAP WHERE AGENT_ID = %s AND SOURCE = 'TRACE'",
        "CONCEPT_LINKS_MAPPED": f"SELECT COUNT(*) AS N FROM {FW}.CONCEPT_MAP WHERE AGENT_ID = %s",
        "PENDING_PROPOSALS": f"SELECT COUNT(*) AS N FROM {FW}.PROPOSED_CONCEPTS WHERE AGENT_ID = %s AND STATUS = 'proposed'",
        "PENDING_ESCALATIONS": f"SELECT COUNT(*) AS N FROM {FW}.QUEUE WHERE AGENT_ID = %s AND STATUS IN ('pending', 'PENDING', 'drafted')",
        "JUDGE_SCORES": f"SELECT COUNT(*) AS N FROM {FW}.SCORES WHERE AGENT_ID = %s",
        "DATASET_VERSIONS": f"SELECT COUNT(*) AS N FROM {FW}.DATASET_VERSIONS WHERE AGENT_ID = %s",
        "VARIANTS": f"SELECT COUNT(*) AS N FROM {FW}.VARIANTS WHERE AGENT_ID = %s",
    }.items():
        kpi[key] = (q1(sql, (a,)) or {}).get("N")
    # every day of the last 30, zero-filled; production split into real users vs simulated (SIM_RUNS)
    daily = qs(f"""WITH days AS (SELECT DATEADD(day, -SEQ4(), CURRENT_DATE()) AS DAY FROM TABLE(GENERATOR(ROWCOUNT => 30))),
                   t AS (SELECT DATE_TRUNC('day', t.START_TS)::DATE AS DAY,
                                CASE WHEN t.SOURCE = 'EVAL' THEN 'EVAL' WHEN s.REQUEST_ID IS NOT NULL THEN 'SIM' ELSE 'PROD' END AS SRC
                         FROM {FW}.V_TRACES t
                         LEFT JOIN (SELECT DISTINCT REQUEST_ID FROM {FW}.SIM_RUNS WHERE AGENT_ID = %(a)s AND REQUEST_ID IS NOT NULL) s
                           ON s.REQUEST_ID = t.REQUEST_ID
                         WHERE t.AGENT_ID = %(a)s AND t.START_TS >= DATEADD(day, -29, CURRENT_DATE()))
                   SELECT TO_VARCHAR(d.DAY, 'YYYY-MM-DD') AS DAY, COUNT_IF(t.SRC = 'PROD') AS PROD, COUNT_IF(t.SRC = 'SIM') AS SIM,
                          COUNT_IF(t.SRC = 'EVAL') AS EVAL
                   FROM days d LEFT JOIN t ON t.DAY = d.DAY GROUP BY 1 ORDER BY 1""", {"a": a})
    loops = qs(f"SELECT * FROM {FW}.LOOP_RUNS WHERE AGENT_ID = %s ORDER BY STARTED_AT DESC LIMIT 10", (a,))
    wm = qs(f"SELECT STEP, LAST_TS, LAST_RUN, ROWS_DONE FROM {FW}.WATERMARKS WHERE AGENT_ID = %s ORDER BY STEP", (a,))
    return {"kpi": kpi, "daily": daily, "loops": loops, "watermarks": wm, "scope": trace_scope(a),
            "agent": q1(f"SELECT * FROM {FW}.AGENTS WHERE AGENT_ID = %s", (a,))}


def register(app):
    router.register(app)
