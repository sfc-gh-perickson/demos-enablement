"""Trace list and single-trace detail."""
import json

from fastapi import HTTPException

from common import Routes, A, FW, q1, qs
from routes.evalset import scope_aliases

router = Routes()


# ------------------------------------------------------------------ traces
@router.get("/api/traces")
def traces(agent: str = None, source: str = None, alias: str = None, concept: str = None, search: str = None,
           limit: int = 100, versions: str = "prod"):
    a = A(agent)
    where, p = ["t.AGENT_ID = %(a)s"], {"a": a, "lim": min(limit, 500)}
    scope = scope_aliases(a, versions)
    if scope and not alias:
        alias = scope[0]
    if source:
        where.append("t.SOURCE = %(src)s"); p["src"] = source.upper()
    if alias:
        where.append("t.ALIAS = %(al)s"); p["al"] = alias.upper()
    if search:
        where.append("t.QUESTION ILIKE %(s)s"); p["s"] = f"%{search}%"
    if concept:
        where.append(f"""EXISTS (SELECT 1 FROM {FW}.CONCEPT_MAP cm WHERE cm.AGENT_ID = t.AGENT_ID
                         AND cm.SOURCE_ID = t.REQUEST_ID AND cm.CONCEPT_ID = %(c)s)"""); p["c"] = concept
    rows = qs(f"""SELECT t.REQUEST_ID, t.START_TS, t.ALIAS, t.VERSION_NAME, t.SOURCE, t.RUN_NAME, t.USER_NAME,
                         LEFT(t.QUESTION, 400) AS QUESTION, t.STATUS, t.DURATION_MS, t.TOTAL_TOKENS, t.TOOLS_USED, t.N_SQL_ERRORS,
                         f.POSITIVE
                  FROM {FW}.V_TRACES t
                  LEFT JOIN (SELECT REQUEST_ID, BOOLAND_AGG(POSITIVE) AS POSITIVE FROM {FW}.V_FEEDBACK
                             WHERE AGENT_ID = %(a)s GROUP BY 1) f ON f.REQUEST_ID = t.REQUEST_ID
                  WHERE {' AND '.join(where)} ORDER BY t.START_TS DESC LIMIT %(lim)s""", p)
    ids = [r["REQUEST_ID"] for r in rows]
    if ids:
        cmap = {}
        for r in qs(f"""SELECT SOURCE_ID, ARRAY_AGG(DISTINCT CONCEPT_ID) AS C FROM {FW}.CONCEPT_MAP
                        WHERE AGENT_ID = %s AND SOURCE = 'TRACE' AND ARRAY_CONTAINS(SOURCE_ID::VARIANT, PARSE_JSON(%s))
                        GROUP BY 1""", (a, json.dumps(ids))):
            cmap[r["SOURCE_ID"]] = r["C"]
        for r in rows:
            r["CONCEPTS"] = cmap.get(r["REQUEST_ID"], [])
    return {"traces": rows}


def result_table(raw, seen=None, max_rows=200):
    """Snowflake jsonv2 result set from a SQL step -> {columns, rows, num_rows, truncated}. The same result is logged on
    both the analyst span and its inner SQL span; `seen` drops the duplicate."""
    if not raw:
        return None
    try:
        r = json.loads(raw) if isinstance(raw, str) else raw
        if isinstance(r, str):
            r = json.loads(r)
    except ValueError:
        return None
    if not isinstance(r, dict):
        return None
    meta = r.get("resultSetMetaData") or {}
    cols = [{"name": c.get("name"), "type": c.get("type")} for c in meta.get("rowType") or []]
    data = r.get("data") or []
    if not cols:
        return None
    key = hash(json.dumps(data[:20], default=str) + json.dumps(cols))
    if seen is not None:
        if key in seen:
            return None
        seen.add(key)
    return {"columns": cols, "rows": data[:max_rows], "num_rows": meta.get("numRows", len(data)), "truncated": len(data) > max_rows}


def chart_spec(raw):
    """data_to_chart response: a Vega-Lite spec (JSON string, sometimes double-encoded)."""
    if not raw:
        return None
    try:
        v = json.loads(raw) if isinstance(raw, str) else raw
        if isinstance(v, str):
            v = json.loads(v)
    except ValueError:
        return None
    return v if isinstance(v, dict) and ("mark" in v or "layer" in v or "$schema" in v) else None


@router.get("/api/traces/{request_id}")
def trace(request_id: str, agent: str = None):
    a = A(agent)
    t = q1(f"SELECT * FROM {FW}.V_TRACES WHERE AGENT_ID = %s AND REQUEST_ID = %s", (a, request_id))
    if not t:
        raise HTTPException(404, "trace not found")
    steps = qs(f"""SELECT SPAN_NAME, STEP_KIND, STEP_NUMBER, TOOL_NAME, TOOL_TYPE, TOOL_ARGS, MODEL, SQL_TEXT,
                          VERIFIED_QUERY_USED, SEARCH_QUERY, LEFT(RESULT_TEXT, 1500) AS RESULT_TEXT, STEP_RESPONSE,
                          LEFT(THINKING, 2000) AS THINKING, STATUS, STATUS_DESCRIPTION, DURATION_MS, TOTAL_TOKENS, START_TIMESTAMP,
                          ATTRS:"snow.ai.observability.agent.tool.sql_execution.result"::STRING AS SQL_RESULT,
                          ATTRS:"snow.ai.observability.agent.tool.chart_generation.response"::STRING AS CHART_SPEC
                   FROM {FW}.V_TRACE_STEPS WHERE AGENT_ID = %s AND REQUEST_ID = %s
                     AND STEP_KIND NOT IN ('ROOT', 'OTHER') ORDER BY START_TIMESTAMP""", (a, request_id))
    seen_results = set()
    for st in steps:
        st["RESULT_TABLE"] = result_table(st.pop("SQL_RESULT", None), seen_results)
        st["CHART"] = chart_spec(st.pop("CHART_SPEC", None))
    cands = qs(f"SELECT CANDIDATE_ID, TURN_NO, INTENT_TEXT, EVIDENCE_SPAN, LAYER_HINT, ATTRS FROM {FW}.INTENT_CANDIDATES "
               f"WHERE AGENT_ID = %s AND SOURCE = 'TRACE' AND SOURCE_ID = %s ORDER BY CANDIDATE_ID", (a, request_id))
    concepts = qs(f"""SELECT cm.CANDIDATE_ID, cm.CONCEPT_ID, c.NAME, cm.LAYER, cm.ROLE, cm.CONFIDENCE, cm.EVIDENCE_SPAN, cm.METHOD
                      FROM {FW}.CONCEPT_MAP cm
                      LEFT JOIN {FW}.CONCEPTS c ON c.AGENT_ID = cm.AGENT_ID AND c.CONCEPT_ID = cm.CONCEPT_ID
                      WHERE cm.AGENT_ID = %s AND cm.SOURCE = 'TRACE' AND cm.SOURCE_ID = %s
                      ORDER BY cm.LAYER, cm.ROLE, cm.CONFIDENCE DESC""", (a, request_id))
    # eval-run traces carry their eval-set question's classification (LINK_RUNS): show that question's intent
    # candidates, keyed the way the copied concept rows reference them ('row:<candidate>')
    classified_by = None
    if any(c["METHOD"] == "EVAL_ROW" for c in concepts):
        row = q1(f"SELECT ROW_ID FROM {FW}.RUN_RESULTS WHERE AGENT_ID = %s AND REQUEST_ID = %s AND ROW_ID IS NOT NULL", (a, request_id))
        if row:
            cands = qs(f"""SELECT 'row:' || CANDIDATE_ID AS CANDIDATE_ID, TURN_NO, INTENT_TEXT, EVIDENCE_SPAN, LAYER_HINT, ATTRS
                           FROM {FW}.INTENT_CANDIDATES WHERE AGENT_ID = %s AND SOURCE = 'EVAL_ROW' AND SOURCE_ID = %s
                           ORDER BY CANDIDATE_ID""", (a, str(row["ROW_ID"])))
            classified_by = "eval_question"
    fb = qs(f"SELECT TS, POSITIVE, FEEDBACK_MESSAGE, CATEGORIES FROM {FW}.V_FEEDBACK WHERE AGENT_ID = %s AND REQUEST_ID = %s",
            (a, request_id))
    builtin = qs(f"SELECT METRIC_NAME, SCORE, EXPLANATION FROM {FW}.V_EVAL_SCORES WHERE AGENT_ID = %s AND REQUEST_ID = %s",
                 (a, request_id))
    # newest version of each judge that scored this trace (older versions' scores stay in SCORES)
    judged = qs(f"""SELECT s.* FROM {FW}.SCORES s
                    JOIN {FW}.JUDGE_VERSIONS v ON v.AGENT_ID = s.AGENT_ID AND v.JUDGE_VERSION_ID = s.JUDGE_VERSION_ID
                    WHERE s.AGENT_ID = %s AND s.REQUEST_ID = %s
                    QUALIFY ROW_NUMBER() OVER (PARTITION BY s.METRIC ORDER BY v.VERSION_NO DESC) = 1
                    ORDER BY s.METRIC""", (a, request_id))
    planted = qs(f"SELECT PLANTED_CONCEPTS, PLANTED_FAILURE, PERSONA_ID FROM {FW}.V_SIM_TRUTH WHERE AGENT_ID = %s AND REQUEST_ID = %s",
                 (a, request_id))
    reph = qs(f"SELECT * FROM {FW}.V_REPHRASES WHERE AGENT_ID = %s AND (REQUEST_ID = %s OR REPHRASE_REQUEST_ID = %s)",
              (a, request_id, request_id))
    assets = qs(f"""SELECT ASSET_TYPE, ASSET_ID, ASSET_NAME, ASSET_KIND, DETAIL:roles AS ROLES FROM {FW}.TRACE_ASSETS
                    WHERE AGENT_ID = %s AND REQUEST_ID = %s ORDER BY ASSET_TYPE, ASSET_NAME""", (a, request_id))
    sources = qs(f"""SELECT s.CONCEPT_ID, c.NAME, LISTAGG(s.SOURCE, '+') WITHIN GROUP (ORDER BY s.SOURCE) AS SRC
                     FROM {FW}.V_TRACE_CONCEPT_SOURCE s
                     LEFT JOIN {FW}.CONCEPTS c ON c.AGENT_ID = s.AGENT_ID AND c.CONCEPT_ID = s.CONCEPT_ID
                     WHERE s.AGENT_ID = %s AND s.REQUEST_ID = %s GROUP BY 1, 2 ORDER BY 3, 2""", (a, request_id))
    return {"trace": t, "steps": steps, "candidates": cands, "concepts": concepts, "feedback": fb,
            "builtin_scores": builtin, "judge_scores": judged, "planted": planted, "rephrases": reph,
            "assets": assets, "concept_sources": sources, "classified_by": classified_by}


def register(app):
    router.register(app)
