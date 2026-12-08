"""Eval set status and runs, plus the metric helpers every page shares (prod alias, coverage, pass counts, judge labels)."""
import json
import re

from fastapi import HTTPException
from pydantic import BaseModel

from common import Routes, A, FW, JOBS, background, jv, per_request, q1, qs, setting, trace_scope

router = Routes()


# ------------------------------------------------------------------ ontology-first views
# Health of a concept = eval answer_correctness on the prod alias when it has eval records, else the mean production
# judge score (reference-free, indicative until a judge is calibrated), else null (untested).
@per_request
def prod_alias(a):
    return (q1(f"SELECT PROD_ALIAS FROM {FW}.AGENTS WHERE AGENT_ID = %s", (a,)) or {}).get("PROD_ALIAS")


def alias_scores(a):
    """{concept_id: {alias: {"ac": weighted answer_correctness, "n": records}}} from EVAL_CONCEPT."""
    rows = qs(f"""SELECT CONCEPT_ID, ALIAS, SUM(ANSWER_CORRECTNESS * N_RECORDS) / NULLIF(SUM(IFF(ANSWER_CORRECTNESS IS NULL, 0, N_RECORDS)), 0) AS AC,
                         SUM(N_RECORDS) AS N
                  FROM {FW}.EVAL_CONCEPT WHERE AGENT_ID = %s AND ALIAS IS NOT NULL GROUP BY 1, 2""", (a,))
    out = {}
    for r in rows:
        out.setdefault(r["CONCEPT_ID"], {})[r["ALIAS"]] = {"ac": r["AC"], "n": r["N"]}
    return out


def aliases_in_order(a, scores):
    seen = {al for s in scores.values() for al in s}
    vers = qs(f"SELECT ALIAS, VERSION_NAME, CREATED_ON FROM {FW}.AGENT_VERSIONS WHERE AGENT_ID = %s AND ALIAS IS NOT NULL "
              f"ORDER BY CREATED_ON", (a,))
    ordered = [v["ALIAS"] for v in vers if v["ALIAS"] in seen]
    return ordered + sorted(seen - set(ordered))


def concept_health(cov, sc, palias):
    p = (sc or {}).get(palias) or {}
    if p.get("ac") is not None:
        return p["ac"], "eval"
    if cov and cov.get("PROD_RF") is not None:
        return cov["PROD_RF"], "judge"
    return None, None


# versions=prod -> only the production alias (AGENTS.PROD_ALIAS); versions=all -> every agent version.
@per_request
def scope_aliases(a, versions):
    if (versions or "prod").lower() == "all" or trace_scope(a)["scope"] != "all":   # eval-only: runs span every variant
        return None
    pa = prod_alias(a)
    return [pa] if pa else None


def alias_sql(col, aliases):
    """(sql fragment, params) restricting col to the scoped aliases; ('', []) when unscoped."""
    if not aliases:
        return "", []
    return f" AND {col} IN ({', '.join(['%s'] * len(aliases))})", list(aliases)


@per_request
def scoped_coverage(a, aliases):
    """COVERAGE with production traffic recomputed for the scoped aliases (same status rule as 09_facts)."""
    cov = {r["CONCEPT_ID"]: dict(r) for r in qs(f"SELECT * FROM {FW}.COVERAGE WHERE AGENT_ID = %s", (a,))}
    if not aliases:
        return cov
    f, fp = alias_sql("ALIAS", aliases)
    prod = {r["CONCEPT_ID"]: r for r in qs(f"""SELECT CONCEPT_ID, COUNT(DISTINCT REQUEST_ID) AS N, AVG(RF_MEAN) AS RF,
                                                     AVG(IFF(IS_REPHRASED OR FEEDBACK_POSITIVE = FALSE, 1, 0)) AS FR
                                              FROM {FW}.TRACE_CONCEPT WHERE AGENT_ID = %s AND SOURCE = 'PROD'{f}
                                              GROUP BY 1""", (a, *fp))}
    tot = (q1(f"SELECT COUNT(*) AS N FROM {FW}.TRACE_BASE WHERE AGENT_ID = %s AND SOURCE = 'PROD'{f}", (a, *fp)) or {}).get("N") or 0
    for cid in set(cov) | set(prod):
        v = cov.setdefault(cid, {"CONCEPT_ID": cid, "EVAL_ROWS": 0, "EVAL_SHARE": 0})
        p = prod.get(cid) or {}
        n = p.get("N") or 0
        share = n / tot if tot else None
        v.update(PROD_TRACES=n, PROD_SHARE=share, PROD_RF=p.get("RF"), PROD_FRICTION_RATE=p.get("FR"))
        er, es = v.get("EVAL_ROWS") or 0, v.get("EVAL_SHARE") or 0
        v["COVERAGE_STATUS"] = ("UNCOVERED" if er == 0 and n > 0 else "EVAL_ONLY" if n == 0 and er > 0 else None if n == 0
                                else "UNDER" if share and es / share < 0.5 else "OK")
    return cov


def concept_assets(a, aliases, concept_id=None):
    """Assets seen in traces (prod + eval runs) of the scoped versions, joined to the concepts of the same traces.
    One row per (concept, asset): traces, share of the concept's traces, mean judge score, eval correctness."""
    f, fp = alias_sql("tc.ALIAS", aliases)
    cf, cp = ("AND tc.CONCEPT_ID = %s", [concept_id]) if concept_id else ("", [])
    return qs(f"""WITH tc AS (SELECT DISTINCT tc.CONCEPT_ID, tc.REQUEST_ID, tc.RF_MEAN, tc.SOURCE FROM {FW}.TRACE_CONCEPT tc
                              WHERE tc.AGENT_ID = %s {cf}{f}),
                       ac AS (SELECT rs.REQUEST_ID, MAX(rs.SCORE) AS AC FROM {FW}.RUN_SCORES rs
                              WHERE rs.AGENT_ID = %s AND rs.METRIC = 'answer_correctness' GROUP BY 1),
                       n AS (SELECT CONCEPT_ID, COUNT(DISTINCT REQUEST_ID) AS N FROM tc GROUP BY 1)
                  SELECT tc.CONCEPT_ID, ta.ASSET_ID, ANY_VALUE(ta.ASSET_TYPE) AS ASSET_TYPE, ANY_VALUE(ta.ASSET_NAME) AS ASSET_NAME,
                         ANY_VALUE(ta.ASSET_KIND) AS ASSET_KIND, ANY_VALUE(ta.PARENT_ID) AS PARENT_ID, ANY_VALUE(ta.METHOD) AS METHOD,
                         COUNT(DISTINCT tc.REQUEST_ID) AS N, COUNT(DISTINCT tc.REQUEST_ID) / ANY_VALUE(n.N) AS SHARE,
                         COUNT(DISTINCT IFF(tc.SOURCE = 'PROD', tc.REQUEST_ID, NULL)) AS N_PROD,
                         AVG(tc.RF_MEAN) AS RF, AVG(ac.AC) AS AC, COUNT(ac.AC) AS N_AC,
                         COUNT(DISTINCT IFF(ac.AC >= %s, tc.REQUEST_ID, NULL)) AS PASSED
                  FROM tc JOIN {FW}.TRACE_ASSETS ta ON ta.AGENT_ID = %s AND ta.REQUEST_ID = tc.REQUEST_ID
                  JOIN n ON n.CONCEPT_ID = tc.CONCEPT_ID
                  LEFT JOIN ac ON ac.REQUEST_ID = tc.REQUEST_ID
                  GROUP BY 1, 2""", (a, *cp, *fp, a, pass_threshold(a), a))


@per_request
def pass_threshold(a):
    v = setting(a, "correct_threshold")
    return float(v) if v is not None else 0.6


SOURCES = {"asked": "concepts the question asked about", "used": "governed concepts the agent's tool calls used to answer",
           "both": "concepts both asked about and used to answer"}


def pass_counts(a, aliases=None, source="asked"):
    """{concept_id: {alias: {"passed": n, "scored": n}}} - eval-run records linked to the concept whose built-in
    answer_correctness is >= the pass threshold. source picks the link:
      asked - the question was about the concept (eval-row mapping, author concept hints, or the run trace's question)
      used  - the run trace's tool calls touched the concept's governed definition (ASSET_CONCEPT)
      both  - asked AND used"""
    asked = f"""SELECT rr.RUN_NAME, rr.REQUEST_ID, m.CONCEPT_ID FROM {FW}.RUN_RESULTS rr
                JOIN {FW}.CONCEPT_MAP m ON m.AGENT_ID = rr.AGENT_ID AND m.SOURCE = 'EVAL_ROW' AND m.SOURCE_ID = rr.ROW_ID
                WHERE rr.AGENT_ID = %(a)s
                UNION
                SELECT rr.RUN_NAME, rr.REQUEST_ID, h.VALUE::STRING FROM {FW}.RUN_RESULTS rr
                JOIN {FW}.QUESTIONS q ON q.AGENT_ID = rr.AGENT_ID AND q.QUESTION_ID = rr.QUESTION_ID,
                LATERAL FLATTEN(q.CONCEPT_HINTS) h WHERE rr.AGENT_ID = %(a)s
                UNION
                SELECT rr.RUN_NAME, rr.REQUEST_ID, m.CONCEPT_ID FROM {FW}.RUN_RESULTS rr
                JOIN {FW}.CONCEPT_MAP m ON m.AGENT_ID = rr.AGENT_ID AND m.SOURCE = 'TRACE' AND m.SOURCE_ID = rr.REQUEST_ID
                WHERE rr.AGENT_ID = %(a)s"""
    used = f"""SELECT rr.RUN_NAME, rr.REQUEST_ID, u.CONCEPT_ID FROM {FW}.RUN_RESULTS rr
               JOIN {FW}.V_TRACE_CONCEPT_SOURCE u ON u.AGENT_ID = rr.AGENT_ID AND u.REQUEST_ID = rr.REQUEST_ID
                    AND u.SOURCE = 'USED'
               WHERE rr.AGENT_ID = %(a)s"""
    written = asked.rsplit("UNION", 1)[0]  # eval-row mapping + author hints, without the run-trace question mapping
    rc = {"asked": asked, "used": used, "both": f"({asked}) INTERSECT ({used})", "written": written}.get(source, asked)
    rows = qs(f"""WITH rc AS ({rc}),
                    sc AS (SELECT RUN_NAME, REQUEST_ID, MAX(SCORE) AS AC FROM {FW}.RUN_SCORES
                           WHERE AGENT_ID = %(a)s AND METRIC = 'answer_correctness' GROUP BY 1, 2)
                  SELECT rc.CONCEPT_ID, ru.ALIAS, COUNT(DISTINCT rc.REQUEST_ID) AS SCORED,
                         COUNT(DISTINCT IFF(sc.AC >= %(t)s, rc.REQUEST_ID, NULL)) AS PASSED
                  FROM rc JOIN sc ON sc.RUN_NAME = rc.RUN_NAME AND sc.REQUEST_ID = rc.REQUEST_ID
                  JOIN {FW}.RUNS ru ON ru.AGENT_ID = %(a)s AND ru.RUN_NAME = rc.RUN_NAME
                  WHERE ru.ALIAS IS NOT NULL
                  GROUP BY 1, 2""", {"a": a, "t": pass_threshold(a)})
    out = {}
    for r in rows:
        if aliases and r["ALIAS"] not in aliases:
            continue
        out.setdefault(r["CONCEPT_ID"], {})[r["ALIAS"]] = {"passed": r["PASSED"], "scored": r["SCORED"]}
    return out


JUDGE_ORDER = ['answer_correctness_rf', 'groundedness', 'business_rules_rf', 'tool_selection_rf', 'tool_execution_rf', 'scope_refusal']
BUILTIN_LABELS = {"answer_correctness": "answer correctness", "logical_consistency": "logical consistency",
                  "tool_selection_accuracy": "tool selection", "tool_execution_accuracy": "tool execution"}


EVALCFG = {}   # filled by evalconfig.register at startup


def custom_metrics_for(a, alias=None, version_name=None):
    """YAML lines of the promoted flywheel judges for an eval run of this agent version ('' when none promoted)."""
    if not EVALCFG:
        return ""
    vname = EVALCFG["version_for"](a, alias, version_name)
    return EVALCFG["custom_metrics_yaml"](a, vname) or ""


def in_run_judges_many(a, runs):
    """Flywheel judges each eval run scored itself (custom metrics in its config): {run: {metric: version_no}}."""
    out = {r_: {} for r_ in runs}
    if not runs:
        return out
    for row in qs(f"SELECT RUN_NAME, CONFIG:custom_metrics AS C FROM {FW}.RUNS WHERE AGENT_ID = %s "
                  f"AND ARRAY_CONTAINS(RUN_NAME::VARIANT, PARSE_JSON(%s))", (a, json.dumps(list(runs)))):
        for n in jv(row.get("C")) or []:
            m = re.match(r"^fw_(.+)_v([0-9]+)$", str(n))
            if m:
                out.setdefault(row["RUN_NAME"], {})[m.group(1)] = int(m.group(2))
    return out


def in_run_judges(a, run_name):
    return in_run_judges_many(a, [run_name])[run_name]


def run_metrics_many(a, runs, thr):
    """Every metric scored on each eval run, in one query: Cortex Agent Evaluations built-ins (RUN_SCORES) plus the
    newest version of each flywheel judge that scored the run's traces (SCORES). Plain per-metric numbers."""
    if not runs:
        return {}
    rows = qs(f"""SELECT * FROM (SELECT RUN_NAME, 'builtin' AS KIND, METRIC, NULL AS VERSION_NO, COUNT(DISTINCT IFF(SCORE IS NULL, NULL, REQUEST_ID)) AS N,
                         COUNT_IF(SCORE >= %(t)s) AS PASSED, AVG(SCORE) AS AVG_SCORE
                  FROM {FW}.RUN_SCORES WHERE AGENT_ID = %(a)s AND ARRAY_CONTAINS(RUN_NAME::VARIANT, PARSE_JSON(%(r)s)) GROUP BY 1, 3
                  UNION ALL
                  SELECT RUN_NAME, 'judge', METRIC, VERSION_NO, COUNT(DISTINCT IFF(SCORE IS NULL, NULL, REQUEST_ID)), COUNT_IF(SCORE >= %(t)s), AVG(SCORE) FROM (
                    SELECT rr.RUN_NAME, s.METRIC, s.REQUEST_ID, s.SCORE, v.VERSION_NO FROM {FW}.SCORES s
                    JOIN {FW}.RUN_RESULTS rr ON rr.AGENT_ID = s.AGENT_ID AND rr.REQUEST_ID = s.REQUEST_ID
                    JOIN {FW}.JUDGE_VERSIONS v ON v.AGENT_ID = s.AGENT_ID AND v.JUDGE_VERSION_ID = s.JUDGE_VERSION_ID
                    WHERE s.AGENT_ID = %(a)s AND ARRAY_CONTAINS(rr.RUN_NAME::VARIANT, PARSE_JSON(%(r)s))
                    QUALIFY v.VERSION_NO = MAX(v.VERSION_NO) OVER (PARTITION BY rr.RUN_NAME, s.METRIC))
                  GROUP BY 1, 3, 4) WHERE N > 0""", {"a": a, "r": json.dumps(list(runs)), "t": thr})
    labels = {**BUILTIN_LABELS, **judge_labels(a)}
    by = {r_: [] for r_ in runs}
    for r in rows:
        by.setdefault(r["RUN_NAME"], []).append(r)
    return {r_: _metric_rows(rs, labels) for r_, rs in by.items()}


def run_metrics(a, run_name, thr):
    return run_metrics_many(a, [run_name], thr).get(run_name, [])


def _metric_rows(rows, labels):
    order = list(BUILTIN_LABELS)
    out = []
    for r in rows:
        kind, metric, ver, where = r["KIND"], r["METRIC"], r["VERSION_NO"], "app"
        m = re.match(r"^fw_(.+)_v([0-9]+)$", metric) if kind == "builtin" else None
        if m:   # a promoted flywheel judge, scored by the eval run itself as a custom metric
            kind, metric, ver, where = "judge", m.group(1), int(m.group(2)), "eval_run"
        out.append({"kind": kind, "metric": metric, "label": labels.get(metric, metric.replace("_", " ")), "version": ver,
                    "scored_in": where, "scored": r["N"], "passed": r["PASSED"],
                    "avg": round(float(r["AVG_SCORE"]), 3) if r["AVG_SCORE"] is not None else None})
    return sorted(out, key=lambda m: (m["kind"] != "builtin", order.index(m["metric"]) if m["metric"] in order else 99, m["metric"]))


def run_judge_gaps_many(a, runs):
    """Active judges (newest version per metric) that have not scored every trace of each eval run yet, in one query.
    Judges a run scored itself (promoted custom metrics) are not gaps: the app does not score them a second time."""
    if not runs:
        return {}
    own = in_run_judges_many(a, runs)
    out = {r_: [] for r_ in runs}
    for r in qs(f"""SELECT rr.RUN_NAME, j.METRIC FROM {FW}.V_ACTIVE_JUDGES j
            JOIN {FW}.RUN_RESULTS rr ON rr.AGENT_ID = j.AGENT_ID AND ARRAY_CONTAINS(rr.RUN_NAME::VARIANT, PARSE_JSON(%s)) AND rr.REQUEST_ID IS NOT NULL
            JOIN {FW}.V_TRACES t ON t.AGENT_ID = rr.AGENT_ID AND t.REQUEST_ID = rr.REQUEST_ID AND t.QUESTION IS NOT NULL AND t.ANSWER IS NOT NULL
            LEFT JOIN {FW}.V_TRACE_TOOL_INFO ti ON ti.AGENT_ID = rr.AGENT_ID AND ti.REQUEST_ID = rr.REQUEST_ID
            LEFT JOIN {FW}.SCORES s ON s.AGENT_ID = j.AGENT_ID AND s.REQUEST_ID = rr.REQUEST_ID AND s.JUDGE_VERSION_ID = j.JUDGE_VERSION_ID
            WHERE j.AGENT_ID = %s AND j.TIER = 'B' AND (j.APPLIES_TO <> 'DATA' OR COALESCE(ti.N_TOOL_STEPS, 0) > 0)
            GROUP BY 1, 2 HAVING COUNT(DISTINCT s.REQUEST_ID) < COUNT(DISTINCT rr.REQUEST_ID) ORDER BY 2""", (json.dumps(list(runs)), a)):
        if r["METRIC"] not in own.get(r["RUN_NAME"], {}):
            out.setdefault(r["RUN_NAME"], []).append(r["METRIC"])
    return out


def run_judge_gaps(a, run_name):
    return run_judge_gaps_many(a, [run_name]).get(run_name, [])


EVAL_JUDGING = {}   # (agent, run_name) -> job id, so one run is judged once at a time


def judge_eval_run(a, run_name):
    """Score every trace of an eval run with the active judges (SCORE_TRACES on explicit ids), as a background job.
    Eval answers then carry the same judge scores as production answers, next to the Cortex built-in metrics."""
    key = (a, run_name)
    cur = JOBS.get(EVAL_JUDGING.get(key) or "")
    if cur and cur["status"] == "RUNNING":
        return cur
    ids = [r["REQUEST_ID"] for r in qs(f"SELECT DISTINCT REQUEST_ID FROM {FW}.RUN_RESULTS WHERE AGENT_ID = %s AND RUN_NAME = %s AND REQUEST_ID IS NOT NULL",
                                       (a, run_name))]
    metrics = run_judge_gaps(a, run_name)

    def work(job):
        done = {}
        for m in metrics:
            job["log"].append(f"scoring {m}")
            for i in range(0, len(ids), 40):
                chunk = ids[i:i + 40]
                r = q1(f"CALL {FW}.SCORE_TRACES(%s, %s, PARSE_JSON(%s), PARSE_JSON(%s))", (a, len(chunk), json.dumps(chunk), json.dumps([m])))
                res = jv(next(iter(r.values()), {})) if r else {}
                done[m] = done.get(m, 0) + int((res or {}).get("total") or 0)
        return {"run_name": run_name, "scored": done}

    job = background("eval_judge", work, run_name=run_name, metrics=metrics, traces=len(ids))
    EVAL_JUDGING[key] = job["job_id"]
    return job


@per_request
def eval_set_status(a, aliases=None):
    """The ONE source of eval numbers. Each agent has one eval set, versioned v1, v2, ... A run counts only when it
    answered every question of an eval-set version (RUNS.DATASET_VERSION + COVERED, set by LINK_RUNS).
    Per agent version (alias) we take its latest complete run of the newest eval-set version it ran.

    Returns {"current": {"version", "questions"},
             "versions": [{"alias", "dataset_version", "run_name", "started", "correct", "questions", "stale"}],
             "not_run": [aliases with no complete run], "other_runs": n,
             "concepts": {concept_id: {"questions": n in current version,
                                       "by_alias": {alias: {"correct", "questions", "dataset_version"}}}},
             "question_results": {question_id: {alias: score}}}"""
    thr = pass_threshold(a)
    cur = q1(f"""SELECT MAX(DATASET_VERSION) AS V, MAX_BY(N_ROWS, DATASET_VERSION) AS N
                 FROM {FW}.DATASET_VERSIONS WHERE AGENT_ID = %s""", (a,)) or {}
    res = qs(f"""WITH dv AS (SELECT DATASET_VERSION, N_ROWS FROM {FW}.DATASET_VERSIONS WHERE AGENT_ID = %(a)s),
                 pick AS (SELECT ru.RUN_NAME, ru.ALIAS, ru.DATASET_VERSION, ru.STARTED_AT FROM {FW}.RUNS ru
                          JOIN dv ON dv.DATASET_VERSION = ru.DATASET_VERSION
                          WHERE ru.AGENT_ID = %(a)s AND ru.ALIAS IS NOT NULL AND ru.ALIAS <> 'None' AND ru.COVERED >= dv.N_ROWS
                          QUALIFY ROW_NUMBER() OVER (PARTITION BY ru.ALIAS ORDER BY ru.DATASET_VERSION DESC, ru.STARTED_AT DESC) = 1)
                 SELECT p.ALIAS, p.RUN_NAME, p.DATASET_VERSION, p.STARTED_AT, r.QUESTION_ID, MAX(s.SCORE) AS AC
                 FROM pick p
                 JOIN {FW}.DATASET_ROWS r ON r.AGENT_ID = %(a)s AND r.DATASET_VERSION = p.DATASET_VERSION
                 LEFT JOIN {FW}.RUN_RESULTS rr ON rr.AGENT_ID = %(a)s AND rr.RUN_NAME = p.RUN_NAME AND rr.QUESTION_ID = r.QUESTION_ID
                 LEFT JOIN {FW}.RUN_SCORES s ON s.AGENT_ID = %(a)s AND s.RUN_NAME = p.RUN_NAME
                      AND s.REQUEST_ID = rr.REQUEST_ID AND s.METRIC = 'answer_correctness'
                 GROUP BY 1, 2, 3, 4, 5""", {"a": a})
    # concept -> eval questions written for it (eval-row mapping + author hints), version-independent
    qc = qs(f"""SELECT DISTINCT m.CONCEPT_ID, r.QUESTION_ID FROM {FW}.CONCEPT_MAP m
                JOIN {FW}.DATASET_ROWS r ON r.AGENT_ID = m.AGENT_ID AND r.ROW_ID = m.SOURCE_ID
                WHERE m.AGENT_ID = %(a)s AND m.SOURCE = 'EVAL_ROW'
                UNION
                SELECT DISTINCT h.VALUE::STRING, q.QUESTION_ID FROM {FW}.QUESTIONS q, LATERAL FLATTEN(q.CONCEPT_HINTS) h
                WHERE q.AGENT_ID = %(a)s AND q.STATUS <> 'retired'""", {"a": a})
    cur_q = {r["QUESTION_ID"] for r in qs(f"SELECT QUESTION_ID FROM {FW}.DATASET_ROWS WHERE AGENT_ID = %s AND DATASET_VERSION = %s",
                                          (a, cur.get("V")))} if cur.get("V") else set()
    by_concept = {}
    for r in qc:
        by_concept.setdefault(r["CONCEPT_ID"], set()).add(r["QUESTION_ID"])
    versions, qres = {}, {}
    for r in res:
        if aliases and r["ALIAS"] not in aliases:
            continue
        v = versions.setdefault(r["ALIAS"], {"alias": r["ALIAS"], "dataset_version": r["DATASET_VERSION"], "run_name": r["RUN_NAME"],
                                             "started": r["STARTED_AT"], "correct": 0, "questions": 0, "_q": {}})
        v["questions"] += 1
        ok = r["AC"] is not None and r["AC"] >= thr
        v["correct"] += ok
        v["_q"][r["QUESTION_ID"]] = ok
        qres.setdefault(r["QUESTION_ID"], {})[r["ALIAS"]] = r["AC"]
    concepts = {}
    for cid, qids in by_concept.items():
        c = {"questions": len(qids & cur_q), "by_alias": {}}
        for al, v in versions.items():
            mine = [ok for q, ok in v["_q"].items() if q in qids]
            if mine:
                c["by_alias"][al] = {"correct": sum(mine), "questions": len(mine), "dataset_version": v["dataset_version"]}
        concepts[cid] = c
    order = {al: i for i, al in enumerate(aliases_in_order(a, {"_": {al: 1 for al in versions}}))}
    vlist = sorted(versions.values(), key=lambda v: order.get(v["alias"], 99))
    runs = [v["run_name"] for v in vlist]
    mets, gaps = run_metrics_many(a, runs, thr), run_judge_gaps_many(a, runs)
    for v in vlist:
        v.pop("_q")
        v["stale"] = bool(cur.get("V")) and v["dataset_version"] < cur["V"]
        v["metrics"] = mets.get(v["run_name"], [])
        v["judges_missing"] = gaps.get(v["run_name"], [])
        jb = JOBS.get(EVAL_JUDGING.get((a, v["run_name"])) or "")
        v["judging"] = {"job_id": jb["job_id"], "status": jb["status"], "metrics": jb.get("metrics")} if jb else None
    all_aliases = [r["ALIAS"] for r in qs(f"SELECT ALIAS FROM {FW}.AGENT_VERSIONS WHERE AGENT_ID = %s AND ALIAS IS NOT NULL AND ALIAS <> 'None' "
                                          f"ORDER BY CREATED_ON", (a,))]
    other = (q1(f"""SELECT COUNT(*) AS N FROM {FW}.RUNS ru
                    LEFT JOIN {FW}.DATASET_VERSIONS d ON d.AGENT_ID = ru.AGENT_ID AND d.DATASET_VERSION = ru.DATASET_VERSION
                    WHERE ru.AGENT_ID = %s AND (d.DATASET_VERSION IS NULL OR COALESCE(ru.COVERED, 0) < d.N_ROWS)""", (a,))
             or {}).get("N", 0)
    return {"current": {"version": cur.get("V"), "questions": cur.get("N") or 0}, "threshold": thr, "versions": vlist,
            "not_run": [al for al in all_aliases if al not in versions and (not aliases or al in aliases)],
            "other_runs": other, "concepts": concepts, "question_results": qres, "prod_alias": prod_alias(a)}


@router.get("/api/eval-set")
def eval_set(agent: str = None, versions: str = "prod"):
    a = A(agent)
    st = eval_set_status(a, scope_aliases(a, versions))
    st.pop("question_results")
    st.pop("concepts")
    st["running"] = qs(f"""SELECT RUN_NAME, ALIAS, DATASET_VERSION, STARTED_AT FROM {FW}.RUNS
                           WHERE AGENT_ID = %s AND ORIGIN = 'FLYWHEEL' AND COALESCE(COVERED, 0) = 0
                             AND STARTED_AT > DATEADD(day, -2, CURRENT_TIMESTAMP()) ORDER BY STARTED_AT DESC""", (a,))
    return st


class EvalRun(BaseModel):
    alias: str = None


@router.post("/api/eval-set/run")
def eval_set_run(b: EvalRun, agent: str = None):
    """Run the current eval set version, in full, on one agent version (default: production)."""
    a = A(agent)
    alias = b.alias or prod_alias(a)
    v = (q1(f"SELECT MAX(DATASET_VERSION) AS V FROM {FW}.DATASET_VERSIONS WHERE AGENT_ID = %s", (a,)) or {}).get("V")
    r = q1(f"CALL {FW}.START_EVAL(%s, %s, %s, NULL, %s)", (a, alias, v, custom_metrics_for(a, alias) or None))
    out = list(r.values())[0] if r else None
    return json.loads(out) if isinstance(out, str) else out


@router.post("/api/eval-set/refresh")
def eval_set_refresh(agent: str = None):
    """Pick up finished runs: link their records to eval-set questions and copy their scores."""
    a = A(agent)
    r = q1(f"CALL {FW}.LINK_RUNS(%s)", (a,))
    out = list(r.values())[0] if r else None
    out = json.loads(out) if isinstance(out, str) else out
    # newly linked runs get the judges too, so eval answers are scored like production answers
    prod = next((v for v in eval_set_status(a, [prod_alias(a)])["versions"]), None)
    if prod and prod["judges_missing"]:
        job = judge_eval_run(a, prod["run_name"])
        out = {**(out if isinstance(out, dict) else {"result": out}), "judging": {"job_id": job["job_id"], "metrics": job.get("metrics")}}
    return out


class EvalJudge(BaseModel):
    alias: str = None


@router.post("/api/eval-set/judge")
def eval_set_judge(b: EvalJudge, agent: str = None):
    """Score an agent version's latest complete eval run with every active judge (default: production)."""
    a = A(agent)
    v = next((x for x in eval_set_status(a, [b.alias or prod_alias(a)])["versions"]), None)
    if not v:
        raise HTTPException(400, "no complete eval run to judge yet")
    if not v["judges_missing"]:
        return {"status": "DONE", "note": "every active judge has already scored this run"}
    return judge_eval_run(a, v["run_name"])


JUDGE_METRICS = ["answer_correctness_rf", "tool_selection_rf", "tool_execution_rf", "groundedness", "business_rules_rf", "scope_refusal"]


def judge_metrics(a):
    """Enabled reference-free (Tier B) judges of the agent: the seeded six first, then judges added in the app."""
    ms = [r["METRIC"] for r in qs(f"SELECT METRIC FROM {FW}.METRICS WHERE AGENT_ID = %s AND TIER = 'B' AND ENABLED "
                                  f"ORDER BY METRIC", (a,))]
    return [m for m in JUDGE_METRICS if m in ms] + [m for m in ms if m not in JUDGE_METRICS]


SEED_LABELS = {"answer_correctness_rf": "correct", "tool_selection_rf": "right tool", "tool_execution_rf": "right inputs",
               "groundedness": "grounded", "business_rules_rf": "business rules", "scope_refusal": "scope"}


@per_request
def judge_labels(a):
    out = dict(SEED_LABELS)
    for r in qs(f"SELECT METRIC, RUBRIC:label::STRING AS L FROM {FW}.V_ACTIVE_JUDGES WHERE AGENT_ID = %s AND TIER = 'B'", (a,)):
        if r["L"]:
            out[r["METRIC"]] = r["L"]
        out.setdefault(r["METRIC"], r["METRIC"].removesuffix("_rf").replace("_", " "))
    return out


def current_eval_qids(a):
    v = q1(f"SELECT MAX(DATASET_VERSION) AS V FROM {FW}.DATASET_VERSIONS WHERE AGENT_ID = %s", (a,)).get("V")
    if v is None:
        return None, set()
    return v, {r["QUESTION_ID"] for r in qs(f"SELECT DISTINCT QUESTION_ID FROM {FW}.DATASET_ROWS WHERE AGENT_ID = %s AND DATASET_VERSION = %s",
                                            (a, v))}


class NextEval(BaseModel):
    run: bool = True


@router.post("/api/eval-set/next")
def eval_set_next(b: NextEval, agent: str = None):
    """Eval set vN+1 = vN + every approved question (ACCEPT_SUGGESTIONS), then run it on production."""
    a = A(agent)
    ids = [r["SUGGESTION_ID"] for r in qs(f"SELECT SUGGESTION_ID FROM {FW}.SUGGESTED_QUESTIONS WHERE AGENT_ID = %s AND STATUS = 'approved'", (a,))]
    if not ids:
        raise HTTPException(400, "approve at least one question first")
    r = q1(f"CALL {FW}.ACCEPT_SUGGESTIONS(%s, PARSE_JSON(%s), %s)", (a, json.dumps(ids), f"review queue: {len(ids)} approved question(s)"))
    res = jv(next(iter(r.values()), {})) if r else {}
    if not (res or {}).get("ok"):
        raise HTTPException(400, (res or {}).get("error") or "could not create the new eval set version")
    run = eval_set_run(EvalRun(), agent=a) if b.run else None
    return {**res, "run": run}


def register(app):
    router.register(app)
