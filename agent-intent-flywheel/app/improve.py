"""Improve (Cortex Code suggestions) and Pareto lab (suggestion bundles x models -> agent versions -> eval -> frontier).

Registered on the main FastAPI app by server.py (register(app, ctx)). Reuses the EXPERIMENT procedures:
CREATE_VARIANT_VERSION (new committed version + alias, never edits one), START_EVAL (one run per variant on an eval-set
version) and COMPUTE (status, linking, billed credits, frontier). Follows agent-pareto-lab rules: alias = <round>_<name>,
one tool warehouse per variant, one run per variant, a pilot that must score every metric before the rest start,
frontier labeled partial while billing lags, lab warehouses dropped on teardown.
"""
import json
import re
import threading
import time

from fastapi import HTTPException
from pydantic import BaseModel

import coco

DEFAULT_MODELS = ["claude-opus-5-5", "claude-sonnet-5-5", "glm-5.3", "auto"]


def register(app, x):
    """x: namespace of server helpers (DB, A, q, q1, qs, jv, background, JOBS, prod_alias, eval_set_status, run_metrics,
    judge_eval_run, pass_threshold, CONN_NAME)."""
    FW, A, q, q1, qs, jv = x.FW, x.A, x.q, x.q1, x.qs, x.jv

    # ------------------------------------------------------------------ shared helpers
    def prod_version(a):
        pa = x.prod_alias(a)
        r = q1(f"""SELECT VERSION_NAME, SPEC FROM {FW}.AGENT_VERSIONS
                   WHERE AGENT_ID = %s AND VERSION_NAME IS NOT NULL
                     AND (ALIAS = %s OR ARRAY_CONTAINS(%s::VARIANT, ALIASES) OR (UPPER(%s) = 'DEFAULT' AND IS_DEFAULT))
                   ORDER BY CREATED_ON DESC LIMIT 1""", (a, pa, pa, pa))
        if not r:
            raise HTTPException(400, f"production alias {pa} not found in AGENT_VERSIONS")
        return r["VERSION_NAME"], jv(r["SPEC"]) or {}, pa

    def sv_tools(spec):
        """{tool_name: semantic_view_fqn} for the spec's text-to-SQL tools."""
        return {k: (v or {}).get("semantic_view") for k, v in (spec.get("tool_resources") or {}).items() if (v or {}).get("semantic_view")}

    DDL = {}   # fqn -> (fetched_at, ddl): GET_DDL takes ~2 s and the Improve page reads several views per load

    def ddl_of(fqn, fresh=False):
        hit = DDL.get(fqn)
        if hit and not fresh and time.time() - hit[0] < 120:
            return hit[1]
        r = q1("SELECT GET_DDL('SEMANTIC_VIEW', %s) AS D", (fqn,))
        d = (r or {}).get("D") or ""
        DDL[fqn] = (time.time(), d)
        return d

    def fqn_ok(s):
        return bool(re.match(r"^[A-Za-z0-9_$]+\.[A-Za-z0-9_$]+\.[A-Za-z0-9_$]+$", s or ""))

    QC = f"""qc AS (SELECT DISTINCT m.CONCEPT_ID, r.QUESTION_ID FROM {FW}.CONCEPT_MAP m
                    JOIN {FW}.DATASET_ROWS r ON r.AGENT_ID = m.AGENT_ID AND r.ROW_ID = m.SOURCE_ID
                    WHERE m.AGENT_ID = %(a)s AND m.SOURCE = 'EVAL_ROW'
                    UNION
                    SELECT DISTINCT h.VALUE::STRING, q.QUESTION_ID FROM {FW}.QUESTIONS q, LATERAL FLATTEN(q.CONCEPT_HINTS) h
                    WHERE q.AGENT_ID = %(a)s AND q.STATUS <> 'retired')"""

    def run_concepts(a, runs):
        """{run_name: {concept_id: {name, passed, scored}}}: eval questions about each business concept, answered
        correctly (built-in answer correctness >= threshold) in each run."""
        runs = [r for r in runs if r]
        if not runs:
            return {}
        rp = {f"r{i}": r for i, r in enumerate(runs)}
        out = {}
        for r in qs(f"""WITH {QC},
                res AS (SELECT rr.RUN_NAME, rr.QUESTION_ID, MAX(s.SCORE) AS AC FROM {FW}.RUN_RESULTS rr
                        LEFT JOIN {FW}.RUN_SCORES s ON s.AGENT_ID = rr.AGENT_ID AND s.RUN_NAME = rr.RUN_NAME
                             AND s.REQUEST_ID = rr.REQUEST_ID AND s.METRIC = 'answer_correctness'
                        WHERE rr.AGENT_ID = %(a)s AND rr.RUN_NAME IN ({', '.join(f'%({k})s' for k in rp)}) GROUP BY 1, 2)
                SELECT res.RUN_NAME, qc.CONCEPT_ID, c.NAME, COUNT(*) AS SCORED, COUNT_IF(res.AC >= %(t)s) AS PASSED
                FROM res JOIN qc ON qc.QUESTION_ID = res.QUESTION_ID
                JOIN {FW}.CONCEPTS c ON c.AGENT_ID = %(a)s AND c.CONCEPT_ID = qc.CONCEPT_ID AND c.LAYER = 'business'
                WHERE res.AC IS NOT NULL GROUP BY 1, 2, 3""", {"a": a, "t": x.pass_threshold(a), **rp}):
            out.setdefault(r["RUN_NAME"], {})[r["CONCEPT_ID"]] = {"name": r["NAME"], "passed": r["PASSED"], "scored": r["SCORED"]}
        return out

    PERF = {}  # agent -> (time, result): the concept table changes only when runs or judges do

    def concept_perf(a):
        hit = PERF.get(a)
        if hit and time.time() - hit[0] < 120:
            return hit[1]
        out = concept_perf_(a)
        PERF[a] = (time.time(), out)
        return out

    def concept_perf_(a):
        """Per business concept: production questions and how many the correctness judge passed (newest version), and
        eval-set questions answered correctly in production's latest complete run."""
        thr = x.pass_threshold(a)
        pa = x.prod_alias(a)
        run = next(iter(x.eval_set_status(a, [pa])["versions"]), None)
        ev = run_concepts(a, [run["run_name"]]).get(run["run_name"], {}) if run else {}
        prod = {r["CONCEPT_ID"]: r for r in qs(f"""
            WITH j AS (SELECT s.REQUEST_ID, s.SCORE FROM {FW}.SCORES s
                       JOIN {FW}.JUDGE_VERSIONS v ON v.AGENT_ID = s.AGENT_ID AND v.JUDGE_VERSION_ID = s.JUDGE_VERSION_ID
                       WHERE s.AGENT_ID = %(a)s AND s.METRIC = 'answer_correctness_rf'
                       QUALIFY v.VERSION_NO = MAX(v.VERSION_NO) OVER ())
            SELECT s.CONCEPT_ID, COUNT(DISTINCT s.REQUEST_ID) AS N, COUNT(DISTINCT IFF(j.SCORE IS NOT NULL, s.REQUEST_ID, NULL)) AS JUDGED,
                   COUNT(DISTINCT IFF(j.SCORE >= %(t)s, s.REQUEST_ID, NULL)) AS OK
            FROM {FW}.V_TRACE_CONCEPT_SOURCE s
            JOIN {FW}.TRACE_BASE b ON b.AGENT_ID = s.AGENT_ID AND b.REQUEST_ID = s.REQUEST_ID AND b.SOURCE = 'PROD' AND (%(p)s IS NULL OR b.ALIAS = %(p)s)
            LEFT JOIN j ON j.REQUEST_ID = s.REQUEST_ID
            WHERE s.AGENT_ID = %(a)s AND s.SOURCE = 'ASKED' GROUP BY 1""", {"a": a, "t": thr, "p": None if x.trace_scope(a)["scope"] != "all" else pa})}
        out = []
        for c in qs(f"SELECT CONCEPT_ID, NAME FROM {FW}.CONCEPTS WHERE AGENT_ID = %s AND LAYER = 'business' AND STATUS NOT IN ('retired', 'rejected', 'proposed')", (a,)):
            p, e = prod.get(c["CONCEPT_ID"]) or {}, ev.get(c["CONCEPT_ID"]) or {}
            if not p.get("N") and not e.get("scored"):
                continue
            out.append({"id": c["CONCEPT_ID"], "name": c["NAME"], "prod": p.get("N") or 0,
                        "prod_judged": {"passed": p.get("OK") or 0, "scored": p.get("JUDGED") or 0},
                        "eval": {"passed": e.get("passed") or 0, "scored": e.get("scored") or 0}})
        rate = lambda v: v["passed"] / v["scored"] if v["scored"] else 2  # noqa: E731
        out.sort(key=lambda c: (min(rate(c["eval"]), rate(c["prod_judged"])), -c["prod"]))
        return {"concepts": out, "run_name": run and run["run_name"]}

    def create_sv_copy(source, copy, edits):
        """New semantic view `copy` = GET_DDL(source) with the edits applied. Never touches `source`."""
        if not (fqn_ok(source) and fqn_ok(copy)):
            return None, "bad semantic view name"
        new, problems = coco.apply_sv_edits(ddl_of(source, fresh=True), edits)
        if problems:
            return None, "; ".join(problems)
        new, n = re.subn(r"^\s*create\s+(or\s+replace\s+)?semantic\s+view\s+\S+", f"create or replace semantic view {copy}", new, count=1, flags=re.I)
        if not n:
            return None, "could not find the CREATE SEMANTIC VIEW header in the DDL"
        cur = x.conn().cursor()   # raw execute: the DDL may contain '%' that parameter formatting would mangle
        try:
            cur.execute(new)
        except Exception as e:  # noqa: BLE001
            return new, str(e)[:600]
        finally:
            cur.close()
        return new, None

    # ------------------------------------------------------------------ Improve: evidence + Cortex Code suggestions
    def passing_answers(a, run_name, concepts=None, n=14):
        """Eval answers production got right, with the SQL that produced them: the conventions a change must keep.
        Prefers the focus concepts when given, else spreads across concepts."""
        thr = x.pass_threshold(a)
        cfilter = ""
        p = {"a": a, "r": run_name, "t": thr, "n": n}
        if concepts:
            cfilter = f"AND rr.QUESTION_ID IN (SELECT QUESTION_ID FROM qc WHERE CONCEPT_ID IN ({', '.join(f'%(c{i})s' for i in range(len(concepts)))}))"
            p.update({f"c{i}": c for i, c in enumerate(concepts)})
        return qs(f"""WITH {QC},
                ok AS (SELECT rr.QUESTION_ID, rr.REQUEST_ID, MAX(IFF(s.METRIC = 'answer_correctness', s.SCORE, NULL)) AS AC
                       FROM {FW}.RUN_RESULTS rr
                       JOIN {FW}.RUN_SCORES s ON s.AGENT_ID = rr.AGENT_ID AND s.RUN_NAME = rr.RUN_NAME AND s.REQUEST_ID = rr.REQUEST_ID
                       WHERE rr.AGENT_ID = %(a)s AND rr.RUN_NAME = %(r)s {cfilter} GROUP BY 1, 2 HAVING AC >= %(t)s),
                pick AS (SELECT ok.*, ROW_NUMBER() OVER (PARTITION BY COALESCE(MIN(qc.CONCEPT_ID), 'none') ORDER BY ok.QUESTION_ID) AS RN
                         FROM ok LEFT JOIN qc ON qc.QUESTION_ID = ok.QUESTION_ID GROUP BY ok.QUESTION_ID, ok.REQUEST_ID, ok.AC),
                sq AS (SELECT st.REQUEST_ID, st.SQL_TEXT FROM {FW}.V_TRACE_STEPS st JOIN ok ON ok.REQUEST_ID = st.REQUEST_ID
                       WHERE st.AGENT_ID = %(a)s AND st.SQL_TEXT IS NOT NULL AND st.SQL_TEXT NOT ILIKE '%%GET_GLOSSARY_TERM%%'
                       QUALIFY ROW_NUMBER() OVER (PARTITION BY st.REQUEST_ID ORDER BY st.STEP_NUMBER DESC NULLS LAST, LENGTH(st.SQL_TEXT) DESC) = 1)
                SELECT p.QUESTION_ID, LEFT(t.QUESTION, 300) AS QUESTION, LEFT(q.GROUND_TRUTH:ground_truth_output::STRING, 300) AS EXPECTED,
                       LEFT(t.ANSWER, 300) AS ANSWER,
                       LEFT(sq.SQL_TEXT, 1200) AS SQL
                FROM pick p JOIN {FW}.V_TRACES t ON t.AGENT_ID = %(a)s AND t.REQUEST_ID = p.REQUEST_ID
                LEFT JOIN sq ON sq.REQUEST_ID = p.REQUEST_ID
                LEFT JOIN {FW}.QUESTIONS q ON q.AGENT_ID = %(a)s AND q.QUESTION_ID = p.QUESTION_ID
                ORDER BY p.RN, p.QUESTION_ID LIMIT %(n)s""", p)

    def experiment_history(a, base_run, dataset_version, limit_variants=8):
        """Finished experiments on this eval-set version, each vs production's run: what it changed, how correctness moved,
        which concepts gained or lost questions, and the questions it fixed or broke. Lets Cortex Code build on what helped."""
        if not base_run:
            return []
        vs = qs(f"""SELECT v.NAME, v.MODEL, v.BUNDLE, v.EVAL_RUN, c.CORRECT_RATE, c.CREDITS_PER_REQUEST, f.IS_PARETO
                    FROM {FW}.VARIANTS v
                    JOIN {FW}.RUNS ru ON ru.AGENT_ID = v.AGENT_ID AND ru.RUN_NAME = v.EVAL_RUN AND ru.STATUS = 'COMPLETED'
                    LEFT JOIN {FW}.RUN_COST c ON c.AGENT_ID = v.AGENT_ID AND c.RUN_NAME = v.EVAL_RUN
                    LEFT JOIN {FW}.FRONTIER f ON f.AGENT_ID = v.AGENT_ID AND f.RUN_NAME = v.EVAL_RUN
                    WHERE v.AGENT_ID = %s AND ru.DATASET_VERSION = %s AND v.EVAL_RUN <> %s
                    ORDER BY ru.STARTED_AT DESC LIMIT %s""", (a, dataset_version, base_run, limit_variants))
        if not vs:
            return []
        tags = brief_tags(a)
        thr = x.pass_threshold(a)
        rc = run_concepts(a, [base_run] + [v["EVAL_RUN"] for v in vs])
        base_c = rc.get(base_run, {})
        base_ac = {r["QUESTION_ID"]: r for r in qs(f"""SELECT rr.QUESTION_ID, MAX(s.SCORE) AS AC, ANY_VALUE(LEFT(t.QUESTION, 200)) AS Q
                    FROM {FW}.RUN_RESULTS rr JOIN {FW}.RUN_SCORES s ON s.AGENT_ID = rr.AGENT_ID AND s.RUN_NAME = rr.RUN_NAME
                         AND s.REQUEST_ID = rr.REQUEST_ID AND s.METRIC = 'answer_correctness'
                    LEFT JOIN {FW}.V_TRACES t ON t.AGENT_ID = rr.AGENT_ID AND t.REQUEST_ID = rr.REQUEST_ID
                    WHERE rr.AGENT_ID = %s AND rr.RUN_NAME = %s GROUP BY 1""", (a, base_run))}
        out = []
        for v in vs:
            mine = {r["QUESTION_ID"]: r["AC"] for r in qs(f"""SELECT rr.QUESTION_ID, MAX(s.SCORE) AS AC FROM {FW}.RUN_RESULTS rr
                        JOIN {FW}.RUN_SCORES s ON s.AGENT_ID = rr.AGENT_ID AND s.RUN_NAME = rr.RUN_NAME AND s.REQUEST_ID = rr.REQUEST_ID
                             AND s.METRIC = 'answer_correctness'
                        WHERE rr.AGENT_ID = %s AND rr.RUN_NAME = %s GROUP BY 1""", (a, v["EVAL_RUN"]))}
            fixed = [{"question_id": q_, "question": base_ac[q_]["Q"]} for q_, ac in mine.items()
                     if q_ in base_ac and ac is not None and base_ac[q_]["AC"] is not None and base_ac[q_]["AC"] < thr <= ac]
            broke = [{"question_id": q_, "question": base_ac[q_]["Q"]} for q_, ac in mine.items()
                     if q_ in base_ac and ac is not None and base_ac[q_]["AC"] is not None and ac < thr <= base_ac[q_]["AC"]]
            moved = []
            for cid, c in (rc.get(v["EVAL_RUN"]) or {}).items():
                b = base_c.get(cid)
                if b and c["passed"] != b["passed"]:
                    moved.append({"concept": c["name"], "production": f"{b['passed']}/{b['scored']}", "variant": f"{c['passed']}/{c['scored']}",
                                  "delta": c["passed"] - b["passed"]})
            moved.sort(key=lambda m: m["delta"])
            changes = [{"tag": (tags.get(i) or {}).get("tag"), "title": (tags.get(i) or {}).get("title"),
                        "status_now": (tags.get(i) or {}).get("status")} for i in (jv(v["BUNDLE"]) or [])]
            out.append({"variant": v["NAME"], "model": v["MODEL"], "changes": changes or "none (production spec)",
                        "correct_rate": v["CORRECT_RATE"], "credits_per_answer": v["CREDITS_PER_REQUEST"], "on_frontier": v["IS_PARETO"],
                        "fixed": fixed[:8], "broke": broke[:8], "n_fixed": len(fixed), "n_broke": len(broke), "concepts_moved": moved[:12]})
        return out

    def evidence(a, focus=None, concepts=None):
        vname, spec, pa = prod_version(a)
        ins = spec.get("instructions") or {}
        es = x.eval_set_status(a, [pa])
        run = next(iter(es["versions"]), None)
        fails, passing = [], []
        if run:
            fails = qs(f"""SELECT rr.QUESTION_ID, rr.REQUEST_ID, LEFT(t.QUESTION, 400) AS QUESTION,
                                  LEFT(q.GROUND_TRUTH:ground_truth_output::STRING, 500) AS EXPECTED, LEFT(t.ANSWER, 700) AS ANSWER,
                                  MAX(IFF(s.METRIC = 'answer_correctness', s.SCORE, NULL)) AS AC,
                                  MAX(IFF(s.METRIC = 'tool_selection_accuracy', s.SCORE, NULL)) AS TS,
                                  LEFT(MAX(IFF(e.METRIC_NAME = 'answer_correctness', e.EXPLANATION, NULL)), 500) AS WHY
                           FROM {FW}.RUN_RESULTS rr
                           JOIN {FW}.V_TRACES t ON t.AGENT_ID = rr.AGENT_ID AND t.REQUEST_ID = rr.REQUEST_ID
                           LEFT JOIN {FW}.QUESTIONS q ON q.AGENT_ID = rr.AGENT_ID AND q.QUESTION_ID = rr.QUESTION_ID
                           LEFT JOIN {FW}.RUN_SCORES s ON s.AGENT_ID = rr.AGENT_ID AND s.RUN_NAME = rr.RUN_NAME AND s.REQUEST_ID = rr.REQUEST_ID
                           LEFT JOIN {FW}.V_EVAL_SCORES e ON e.AGENT_ID = rr.AGENT_ID AND e.REQUEST_ID = rr.REQUEST_ID
                           WHERE rr.AGENT_ID = %s AND rr.RUN_NAME = %s GROUP BY 1, 2, 3, 4, 5
                           HAVING AC < %s ORDER BY AC LIMIT 60""", (a, run["run_name"], x.pass_threshold(a)))
            if concepts:  # keep the failing questions about the focus concepts
                inq = {r["QUESTION_ID"] for r in qs(f"WITH {QC} SELECT QUESTION_ID FROM qc WHERE CONCEPT_ID IN ({', '.join(f'%(c{i})s' for i in range(len(concepts)))})",
                                                     {"a": a, **{f"c{i}": c for i, c in enumerate(concepts)}})}
                fails = [f for f in fails if f["QUESTION_ID"] in inq]
            fails = fails[:25]
            passing = passing_answers(a, run["run_name"], concepts)
            judges = {}
            for r in qs(f"""SELECT s.REQUEST_ID, s.METRIC, s.SCORE, LEFT(s.REASON, 300) AS REASON FROM {FW}.SCORES s
                            JOIN {FW}.V_ACTIVE_JUDGES j ON j.AGENT_ID = s.AGENT_ID AND j.JUDGE_VERSION_ID = s.JUDGE_VERSION_ID
                            JOIN {FW}.RUN_RESULTS rr ON rr.AGENT_ID = s.AGENT_ID AND rr.REQUEST_ID = s.REQUEST_ID AND rr.RUN_NAME = %s
                            WHERE s.AGENT_ID = %s AND s.SCORE < 1""", (run["run_name"], a)):
                judges.setdefault(r["REQUEST_ID"], []).append(f"{r['METRIC']} {r['SCORE']}: {r['REASON']}")
            for f in fails:
                f["JUDGES"] = judges.get(f["REQUEST_ID"], [])[:4]
        weak = qs(f"""SELECT CONCEPT_ID, CONCEPT_NAME, PROD_TRACES, EVAL_ROWS, ROUND(PROD_RF, 2) AS PROD_RF, ROUND(EVAL_CORRECTNESS, 2) AS EVAL_CORRECTNESS,
                             COVERAGE_STATUS FROM {FW}.COVERAGE WHERE AGENT_ID = %s AND LAYER = 'business'
                      ORDER BY COALESCE(EVAL_CORRECTNESS, PROD_RF, 1), PROD_TRACES DESC""", (a,))
        weak = ([w for w in weak if w["CONCEPT_ID"] in set(concepts)] if concepts else []) or weak[:12]
        names = {r["CONCEPT_ID"]: r["NAME"] for r in qs(f"SELECT CONCEPT_ID, NAME FROM {FW}.CONCEPTS WHERE AGENT_ID = %s", (a,))}
        prior = qs(f"""SELECT KIND, TITLE, STATUS FROM {FW}.BRIEFS WHERE AGENT_ID = %s AND SOURCE = 'COCO'
                       AND STATUS IN ('drafted', 'accepted') ORDER BY CREATED_AT DESC LIMIT 20""", (a,))
        return {"agent": a, "version": vname, "alias": pa, "instructions": {"orchestration": ins.get("orchestration") or "",
                "response": ins.get("response") or ""}, "models": spec.get("models"), "tools": sv_tools(spec),
                "eval_run": run and {"run_name": run["run_name"], "dataset_version": run["dataset_version"],
                                     "correct": run["correct"], "questions": run["questions"]},
                "failing": fails, "passing": passing, "weak_concepts": weak,
                "experiments": experiment_history(a, run and run["run_name"], run and run["dataset_version"]), "existing_suggestions": prior, "focus": focus,
                "focus_concepts": [names.get(c, c) for c in (concepts or [])]}

    def prompt_for(ev):
        focus = {"instructions": "Only propose kind=instructions changes.", "semantic_view": "Only propose kind=semantic_view changes."}.get(ev["focus"] or "", "")
        return (f"Agent {ev['agent']} (version {ev['version']}, alias {ev['alias']}, models {json.dumps(ev['models'])}).\n"
                f"Semantic views it queries (tool -> view): {json.dumps(ev['tools'])}\n\n"
                f"CURRENT ORCHESTRATION INSTRUCTIONS:\n{ev['instructions']['orchestration'] or '(empty)'}\n\n"
                f"CURRENT RESPONSE INSTRUCTIONS:\n{ev['instructions']['response'] or '(empty)'}\n\n"
                f"LATEST EVAL RUN on production: {json.dumps(ev['eval_run'], default=str)}\n"
                f"FAILING EVAL ANSWERS (answer correctness below threshold), with expected answer, agent answer, the built-in "
                f"explanation and flywheel judge reasons:\n{json.dumps(ev['failing'], default=str)[:24000]}\n\n"
                f"PASSING EVAL ANSWERS (production gets these right today; your changes must keep them right). Question, expected "
                f"answer, agent answer and the SQL it ran:\n{json.dumps(ev.get('passing') or [], default=str)[:16000]}\n\n"
                f"EXPERIMENTS ALREADY RUN on this eval set (each vs production's run: what it changed, correctness, concepts that "
                f"gained or lost questions, questions it fixed and broke). Build on changes that helped; for changes that also broke "
                f"questions, explain why and propose a narrower version; do not re-propose what made things worse:\n"
                f"{json.dumps(ev.get('experiments') or [], default=str)[:14000]}\n\n"
                f"WEAKEST BUSINESS CONCEPTS (production judge score, eval correctness, coverage):\n{json.dumps(ev['weak_concepts'], default=str)}\n\n"
                f"SUGGESTIONS ALREADY MADE (do not repeat):\n{json.dumps(ev['existing_suggestions'], default=str)}\n\n"
                f"You may inspect traces with SELECT on {FW}.V_TRACES / {FW}.V_TRACE_STEPS (filter AGENT_ID = '{ev['agent']}' "
                f"and REQUEST_ID) and the semantic view DDL with GET_DDL. {focus}\n"
                + (f"FOCUS: the user wants to improve these business concepts specifically: {', '.join(ev['focus_concepts'])}. "
                   "The failing answers above are limited to questions about them; propose changes that target them without "
                   "hurting other areas.\n" if ev.get("focus_concepts") else "")
                + "Group the failures into patterns. Compare them with the passing answers before deciding what to change, then "
                  "propose the smallest changes most likely to fix the most failing questions without changing the passing ones.")

    class SuggestReq(BaseModel):
        focus: str | None = None          # instructions | semantic_view | None (both)
        concepts: list[str] | None = None # business concept ids to focus on

    @app.post("/api/improve/suggest")
    def improve_suggest(b: SuggestReq, agent: str = None):
        a = A(agent)
        ev = evidence(a, b.focus, b.concepts)
        if not ev["failing"] and not ev["weak_concepts"]:
            raise HTTPException(400, "nothing to improve yet: run the eval set on production first")
        batch = f"cc{__import__('uuid').uuid4().hex[:8]}"

        def work(job):
            job["log"].append(f"evidence: {len(ev['failing'])} failing and {len(ev['passing'])} passing eval answers, "
                              f"{len(ev['experiments'])} earlier experiments, {len(ev['weak_concepts'])} weak concepts"
                              + (f", focus on {', '.join(ev['focus_concepts'])}" if ev["focus_concepts"] else ""))
            res = coco.suggest(prompt_for(ev), connection=x.CONN_NAME, log=lambda m: job["log"].append(m[:200]))
            st = res.get("structured") or {}
            if not st.get("suggestions"):
                raise RuntimeError(res.get("error") or "Cortex Code returned no suggestions")
            ddl_cache = {}
            for s in st["suggestions"]:
                kind = s.get("kind")
                change = {"target": s.get("target"), "risk_to_passing": s.get("risk_to_passing"),
                          "evidence_question_ids": s.get("evidence_question_ids") or [],
                          "evidence_request_ids": s.get("evidence_request_ids") or []}
                ok = True
                if kind == "instructions":
                    field = "response" if (s.get("target") or "").lower().startswith("resp") else "orchestration"
                    before = ev["instructions"][field]
                    after, problems = coco.apply_sv_edits(before, s.get("instruction_edits"))
                    change.update(target=field, before=before, after=after, edits=s.get("instruction_edits") or [], problems=problems)
                    ok = bool(change["edits"]) and not problems and after.strip() != before.strip()
                else:
                    sv = (s.get("target") or "").upper()
                    if sv not in {v.upper() for v in ev["tools"].values()}:
                        sv = next(iter(ev["tools"].values()), sv).upper()
                    ddl_cache.setdefault(sv, ddl_of(sv))
                    _, problems = coco.apply_sv_edits(ddl_cache[sv], s.get("sv_edits"))
                    change.update(target=sv, edits=s.get("sv_edits") or [], problems=problems)
                    ok = bool(change["edits"]) and not problems
                q(f"""INSERT INTO {FW}.BRIEFS (AGENT_ID, CONCEPT_ID, EVIDENCE, FIX_LAYER, DIAGNOSIS, PROPOSED_CHANGE, AUTO_APPLICABLE,
                                                         STATUS, SOURCE, KIND, TITLE, CHANGE, BATCH_ID, SESSION_ID)
                      SELECT %s, NULL, PARSE_JSON(%s), %s, %s, %s, %s, 'drafted', 'COCO', %s, %s, PARSE_JSON(%s), %s, %s""",
                  (a, json.dumps({"summary": st.get("summary"), "cost_usd": res.get("cost_usd"), "turns": res.get("turns"),
                                  "focus": b.focus, "focus_concepts": ev["focus_concepts"]}),
                   "INSTRUCTIONS" if kind == "instructions" else "SEMANTIC_VIEW", s.get("rationale"), s.get("expected_impact"), ok,
                   kind, s.get("title"), json.dumps(change), batch, res.get("session_id")))
            return {"batch_id": batch, "summary": st.get("summary"), "n": len(st["suggestions"]), "session_id": res.get("session_id"),
                    "turns": res.get("turns"), "cost_usd": res.get("cost_usd")}

        return x.background("improve", work, batch_id=batch, agent=a)

    @app.get("/api/improve")
    def improve_list(agent: str = None):
        a = A(agent)
        rows = qs(f"""SELECT b.*, c.COPY_SV, c.STATUS AS COPY_STATUS, c.ERROR AS COPY_ERROR FROM {FW}.BRIEFS b
                      LEFT JOIN {FW}.SV_COPIES c ON c.AGENT_ID = b.AGENT_ID AND c.BRIEF_ID = b.BRIEF_ID
                      WHERE b.AGENT_ID = %s AND b.SOURCE = 'COCO' ORDER BY b.CREATED_AT DESC""", (a,))
        for r in rows:
            r["CHANGE"], r["EVIDENCE"] = jv(r["CHANGE"]), jv(r["EVIDENCE"])
        ddls = {}
        for r in rows:  # re-check drafted view edits against today's DDL (the view, or our matcher, may have changed)
            c = r["CHANGE"] or {}
            if r["KIND"] == "semantic_view" and r["STATUS"] == "drafted" and c.get("target"):
                ddls.setdefault(c["target"], ddl_of(c["target"]))
                _, c["problems"] = coco.apply_sv_edits(ddls[c["target"]], c.get("edits"))
                r["AUTO_APPLICABLE"] = bool(c.get("edits")) and not c["problems"]
        tags = brief_tags(a)
        for r in rows:
            r["TAG"] = (tags.get(r["BRIEF_ID"]) or {}).get("tag")
        batches = {}
        for r in rows:
            bt = batches.setdefault(r["BATCH_ID"], {"batch_id": r["BATCH_ID"], "created": r["CREATED_AT"], "session_id": r["SESSION_ID"],
                                                    "summary": (r["EVIDENCE"] or {}).get("summary"),
                                                    "focus_concepts": (r["EVIDENCE"] or {}).get("focus_concepts"), "n": 0})
            bt["n"] += 1
        running = [{"job_id": j["job_id"], "status": j["status"], "log": j["log"][-6:], "error": j.get("error")}
                   for j in x.JOBS.values() if j["kind"] == "improve" and j.get("agent") == a and j["status"] == "RUNNING"]
        _, spec, pa = prod_version(a)
        return {"suggestions": rows, "batches": list(batches.values()), "running": running, "prod_alias": pa, "tools": sv_tools(spec),
                "concepts": concept_perf(a)["concepts"], "threshold": x.pass_threshold(a)}

    class Decide(BaseModel):
        decision: str                          # accepted | rejected | drafted
        after: str | None = None               # edited instruction text
        edits: list[dict] | None = None        # edited semantic-view edits

    @app.post("/api/improve/{brief_id}")
    def improve_decide(brief_id: str, b: Decide, agent: str = None):
        a = A(agent)
        if b.decision not in ("accepted", "rejected", "drafted"):
            raise HTTPException(400, "decision must be accepted | rejected | drafted")
        r = q1(f"SELECT * FROM {FW}.BRIEFS WHERE AGENT_ID = %s AND BRIEF_ID = %s", (a, brief_id))
        if not r:
            raise HTTPException(404, "suggestion not found")
        ch = jv(r["CHANGE"]) or {}
        if b.after is not None:
            ch["after"] = b.after
        if b.edits is not None:
            ch["edits"] = b.edits
        copy = None
        if b.decision == "accepted" and r["KIND"] == "semantic_view":
            src = ch["target"]
            n = (q1(f"SELECT COUNT(*) AS N FROM {FW}.SV_COPIES WHERE AGENT_ID = %s AND SOURCE_SV = %s", (a, src)) or {}).get("N", 0)
            copy = f"{src}_S{int(n) + 1}"
            ddl, err = create_sv_copy(src, copy, ch.get("edits"))
            q(f"""MERGE INTO {FW}.SV_COPIES t USING (SELECT %s AS A, %s AS B) s ON t.AGENT_ID = s.A AND t.BRIEF_ID = s.B
                  WHEN MATCHED THEN UPDATE SET SOURCE_SV = %s, COPY_SV = %s, DDL = %s, STATUS = %s, ERROR = %s, CREATED_AT = CURRENT_TIMESTAMP()
                  WHEN NOT MATCHED THEN INSERT (AGENT_ID, BRIEF_ID, SOURCE_SV, COPY_SV, DDL, STATUS, ERROR) VALUES (s.A, s.B, %s, %s, %s, %s, %s)""",
              (a, brief_id, src, copy, ddl, "failed" if err else "created", err, src, copy, ddl, "failed" if err else "created", err))
            if err:
                q(f"UPDATE {FW}.BRIEFS SET CHANGE = PARSE_JSON(%s) WHERE AGENT_ID = %s AND BRIEF_ID = %s", (json.dumps(ch), a, brief_id))
                raise HTTPException(400, f"the semantic view copy did not compile, so the suggestion stays a draft: {err}")
        q(f"""UPDATE {FW}.BRIEFS SET STATUS = %s, CHANGE = PARSE_JSON(%s), REVIEWED_AT = CURRENT_TIMESTAMP()
              WHERE AGENT_ID = %s AND BRIEF_ID = %s""", (b.decision, json.dumps(ch), a, brief_id))
        return {"ok": True, "copy_sv": copy}

    # ------------------------------------------------------------------ Pareto lab
    def model_short(m):
        m = (m or "auto").lower()
        for k in ("opus", "sonnet", "haiku", "glm", "llama", "mistral", "gpt", "auto"):
            if k in m:
                return k + re.sub(r"\D", "", m)[:3]
        return re.sub(r"[^a-z0-9]", "", m)[:10]

    STOP = set("a an the to and or of for on in at by as is are be only not no with without from into make apply add use keep "
               "set report all any every each when than then that this their its it before after so "
               "tell encode define require ensure remove allow prefer include handle treat show give state agent agents".split())

    def tag_of(title, taken=()):
        """Short stable name for a suggestion from its title: 'Make Active the default filter for all counts' -> ACTIVE_DEFAULT."""
        words = [w for w in re.findall(r"[A-Za-z0-9]+", title or "") if w.lower() not in STOP]
        t = "_".join(words[:2]).upper()[:18].strip("_") or "CHANGE"
        if t in taken and len(words) > 2:
            t = "_".join(words[:3]).upper()[:22].strip("_")
        n, base = 2, t
        while t in taken:
            t, n = f"{base}{n}", n + 1
        return t

    def brief_tags(a):
        """{brief_id: {tag, title, kind, status}} for every Cortex Code suggestion, in creation order so tags stay stable."""
        out, taken = {}, set()
        for r in qs(f"SELECT BRIEF_ID, TITLE, KIND, STATUS FROM {FW}.BRIEFS WHERE AGENT_ID = %s AND SOURCE = 'COCO' ORDER BY CREATED_AT", (a,)):
            t = tag_of(r["TITLE"], taken)
            taken.add(t)
            out[r["BRIEF_ID"]] = {"tag": t, "title": r["TITLE"], "kind": r["KIND"], "status": r["STATUS"]}
        return out

    def bundle_name(tags):
        """Variant name part for a set of changes: PROD, one tag, two tags joined, or first tag + count."""
        if not tags:
            return "PROD"
        if len(tags) == 1:
            return tags[0]
        if len(tags) == 2 and len(tags[0]) + len(tags[1]) <= 30:
            return f"{tags[0]}_{tags[1]}"
        return f"{tags[0]}_PLUS{len(tags) - 1}"

    def accepted_briefs(a):
        rows = qs(f"""SELECT b.BRIEF_ID, b.KIND, b.TITLE, b.CHANGE, c.COPY_SV FROM {FW}.BRIEFS b
                      LEFT JOIN {FW}.SV_COPIES c ON c.AGENT_ID = b.AGENT_ID AND c.BRIEF_ID = b.BRIEF_ID AND c.STATUS = 'created'
                      WHERE b.AGENT_ID = %s AND b.SOURCE = 'COCO' AND b.STATUS = 'accepted' ORDER BY b.REVIEWED_AT, b.CREATED_AT""", (a,))
        tags = brief_tags(a)
        for r in rows:
            r["CHANGE"] = jv(r["CHANGE"]) or {}
            r["KEY"] = (tags.get(r["BRIEF_ID"]) or {}).get("tag") or "CHANGE"
        return rows

    def bundle_patch(a, spec, briefs, round_id, name):
        """Merge patch for a bundle of accepted suggestions. Several semantic-view edits on the same view are combined
        into one new copy (<view>_<ROUND>_<NAME>) so they are tested together."""
        patch, notes = {}, []
        by_sv = {}
        for b in briefs:
            ch = b["CHANGE"]
            if b["KIND"] == "instructions":
                patch.setdefault("instructions", {})[ch["target"]] = ch["after"]
            else:
                by_sv.setdefault(ch["target"], []).append(b)
        tools = sv_tools(spec)
        for sv, bs in by_sv.items():
            if len(bs) == 1 and bs[0]["COPY_SV"]:
                target = bs[0]["COPY_SV"]
            else:
                target = f"{sv}_{round_id}_{name}".upper()
                _, err = create_sv_copy(sv, target, [e for b in bs for e in b["CHANGE"].get("edits") or []])
                if err:
                    raise RuntimeError(f"combined semantic view {target} did not compile: {err}")
                notes.append(f"combined {len(bs)} semantic-view suggestions into {target}")
            for tool, fqn in tools.items():
                if (fqn or "").upper() == sv.upper():
                    patch.setdefault("tool_resources", {}).setdefault(tool, {})["semantic_view"] = target
        return patch, notes

    def with_model(patch, model):
        """Variants keep production's tool warehouses: cost comes from the agent's billed credits per request."""
        p = json.loads(json.dumps(patch))
        if model:
            p.setdefault("models", {})["orchestration"] = model
        return p

    def warehouse_restore(spec, prod_spec):
        """Merge patch putting each tool back on production's warehouse (older variants ran on per-variant lab warehouses)."""
        pw = {k: ((v or {}).get("execution_environment") or {}).get("warehouse") for k, v in (prod_spec.get("tool_resources") or {}).items()}
        dflt = next((w for w in pw.values() if w), None)
        p = {}
        for tool, res in (spec.get("tool_resources") or {}).items():
            ee = (res or {}).get("execution_environment")
            want = pw.get(tool) or dflt
            if ee and want and ee.get("warehouse") != want:
                p.setdefault("tool_resources", {})[tool] = {"execution_environment": {**ee, "warehouse": want}}
        return p

    def merge(t, pt):
        if not isinstance(pt, dict):
            return pt
        o = dict(t) if isinstance(t, dict) else {}
        for k, v in pt.items():
            o[k] = merge(o.get(k), v)
        return o

    @app.get("/api/lab")
    def lab(agent: str = None):
        a = A(agent)
        vname, spec, pa = prod_version(a)
        briefs = accepted_briefs(a)
        models = sorted({r["M"] for r in qs(f"SELECT DISTINCT SPEC:models:orchestration::STRING AS M FROM {FW}.AGENT_VERSIONS WHERE AGENT_ID = %s", (a,)) if r["M"]}
                        | set(DEFAULT_MODELS))
        rounds = qs(f"SELECT * FROM {FW}.LAB_ROUNDS WHERE AGENT_ID = %s ORDER BY CREATED_AT DESC", (a,))
        cur = x.eval_set_status(a)["current"]
        thr = x.pass_threshold(a)
        for r in rounds:
            r["MATRIX"], r["WAREHOUSES"] = jv(r["MATRIX"]), jv(r["WAREHOUSES"])
            vs = qs(f"""SELECT v.VARIANT_ID, v.NAME, v.MODEL, v.BUNDLE, v.ALIAS, v.VERSION_NAME, v.EVAL_RUN, v.STATUS, v.NOTE, v.PATCH, v.WAREHOUSE,
                               ru.STATUS AS RUN_STATUS, c.N_RECORDS, c.N_BILLED, c.CREDITS_PER_REQUEST, c.CORRECT_RATE, c.P95_MS,
                               f.IS_PARETO, f.DOMINATED_BY, f.NOTE AS FRONTIER_NOTE
                        FROM {FW}.VARIANTS v
                        LEFT JOIN {FW}.RUNS ru ON ru.AGENT_ID = v.AGENT_ID AND ru.RUN_NAME = v.EVAL_RUN
                        LEFT JOIN {FW}.RUN_COST c ON c.AGENT_ID = v.AGENT_ID AND c.RUN_NAME = v.EVAL_RUN
                        LEFT JOIN {FW}.FRONTIER f ON f.AGENT_ID = v.AGENT_ID AND f.RUN_NAME = v.EVAL_RUN
                        WHERE v.AGENT_ID = %s AND v.ROUND_ID = %s ORDER BY v.CREATED_AT""", (a, r["ROUND_ID"]))
            mets = x.run_metrics_many(a, [v["EVAL_RUN"] for v in vs if v["EVAL_RUN"] and v["RUN_STATUS"] == "COMPLETED"], thr)
            for v in vs:
                v["PATCH"], v["BUNDLE"], v["DOMINATED_BY"] = jv(v["PATCH"]), jv(v["BUNDLE"]), jv(v["DOMINATED_BY"])
                v["metrics"] = mets.get(v["EVAL_RUN"], []) if v["EVAL_RUN"] and v["RUN_STATUS"] == "COMPLETED" else []
            r["variants"] = vs
            # baseline: production's latest complete run of the same eval-set version, for comparison
            base = q1(f"""SELECT c.RUN_NAME, c.CREDITS_PER_REQUEST, c.CORRECT_RATE, c.N_RECORDS, c.N_BILLED, c.P95_MS, f.IS_PARETO
                          FROM {FW}.RUN_COST c LEFT JOIN {FW}.FRONTIER f ON f.AGENT_ID = c.AGENT_ID AND f.RUN_NAME = c.RUN_NAME
                          WHERE c.AGENT_ID = %s AND c.ALIAS = %s AND c.DATASET_VERSION = %s ORDER BY c.RUN_NAME DESC LIMIT 1""",
                      (a, pa, r["DATASET_VERSION"]))
            if base:
                base["metrics"] = x.run_metrics(a, base["RUN_NAME"], thr)
            r["baseline"] = base
            runs = {v["NAME"]: v["EVAL_RUN"] for v in vs if v["RUN_STATUS"] == "COMPLETED"}
            if base:
                runs = {"baseline": base["RUN_NAME"], **runs}
            rc = run_concepts(a, list(runs.values()))
            cs = {}
            for key, run in runs.items():
                for cid, c in (rc.get(run) or {}).items():
                    cs.setdefault(cid, {"id": cid, "name": c["name"], "by": {}})["by"][key] = {"passed": c["passed"], "scored": c["scored"]}
            r["concepts"] = sorted(cs.values(), key=lambda c: ((c["by"].get("baseline") or {"passed": 0, "scored": 1})["passed"]
                                                               / max(1, (c["by"].get("baseline") or {"scored": 1})["scored"]), c["name"]))
            r["checked_at"] = CHECKED.get((a, r["ROUND_ID"]))
        n = (q1(f"SELECT COUNT(*) AS N FROM {FW}.LAB_ROUNDS WHERE AGENT_ID = %s", (a,)) or {}).get("N", 0)
        return {"prod_alias": pa, "prod_version": vname, "prod_model": (spec.get("models") or {}).get("orchestration"),
                "suggestions": [{"id": b["BRIEF_ID"], "key": b["KEY"], "kind": b["KIND"], "title": b["TITLE"], "copy_sv": b["COPY_SV"]} for b in briefs],
                "changes": brief_tags(a),
                "models": models, "rounds": [r for r in rounds if not re.match(r"^P[0-9]+$", r["ROUND_ID"])],
                "promotion": (q1(f"""SELECT p.*, v.NAME AS VARIANT_NAME FROM {FW}.PROMOTIONS p
                                     LEFT JOIN {FW}.VARIANTS v ON v.AGENT_ID = p.AGENT_ID AND v.VARIANT_ID = p.VARIANT_ID
                                     WHERE p.AGENT_ID = %s AND p.ROLLED_BACK_AT IS NULL ORDER BY p.CREATED_AT DESC LIMIT 1""", (a,)) or None),
                "next_round": f"L{int(n) + 1}", "eval_set": cur, "threshold": thr}

    class Cell(BaseModel):
        bundle: list[str]       # brief ids ([] = production as is)
        model: str | None = None

    class RoundReq(BaseModel):
        cells: list[Cell]

    @app.post("/api/lab/round")
    def lab_round(b: RoundReq, agent: str = None):
        """Plan a round (one variant per bundle x model cell) and launch it: create every version, then start every eval run."""
        a = A(agent)
        if not b.cells:
            raise HTTPException(400, "pick at least one configuration")
        if len(b.cells) > 12:
            raise HTTPException(400, "at most 12 variants per round (cost scales with variants x questions)")
        vname, spec, pa = prod_version(a)
        briefs = {x_["BRIEF_ID"]: x_ for x_ in accepted_briefs(a)}
        n = (q1(f"SELECT COUNT(*) AS N FROM {FW}.LAB_ROUNDS WHERE AGENT_ID = %s", (a,)) or {}).get("N", 0)
        rid = f"L{int(n) + 1}"
        cur = x.eval_set_status(a)["current"]["version"]
        seen, rows = set(), []
        for c in b.cells:
            bs = [briefs[i] for i in c.bundle if i in briefs]
            if len(bs) != len(c.bundle):
                raise HTTPException(400, "a configuration uses a suggestion that is not accepted")
            mshort = model_short(c.model or (spec.get("models") or {}).get("orchestration")).upper()
            name = f"{bundle_name([x_['KEY'] for x_ in bs])}"[:40 - len(mshort) - 1] + f"_{mshort}"
            if name in seen:
                continue
            seen.add(name)
            rows.append((name, c.model, [x_["BRIEF_ID"] for x_ in bs]))
        q(f"""INSERT INTO {FW}.LAB_ROUNDS (AGENT_ID, ROUND_ID, DATASET_VERSION, MATRIX, STATUS, WAREHOUSES)
              SELECT %s, %s, %s, PARSE_JSON(%s), 'planned', PARSE_JSON('[]')""",
          (a, rid, cur, json.dumps([{"name": n_, "model": m, "bundle": bl} for n_, m, bl in rows])))
        for name, model, bl in rows:
            q(f"""INSERT INTO {FW}.VARIANTS (AGENT_ID, NAME, BASE_VERSION, PATCH, STATUS, ROUND_ID, MODEL, BUNDLE, WAREHOUSE, NOTE)
                  SELECT %s, %s, %s, PARSE_JSON('{{}}'), 'drafted', %s, %s, PARSE_JSON(%s), NULL, %s""",
              (a, name, vname, rid, model or (spec.get("models") or {}).get("orchestration"), json.dumps(bl), f"lab round {rid}"))
        job = launch_job(a, rid)
        return {"round_id": rid, "variants": [r[0] for r in rows], "dataset_version": cur, **job}

    def round_variants(a, rid):
        return qs(f"SELECT * FROM {FW}.VARIANTS WHERE AGENT_ID = %s AND ROUND_ID = %s ORDER BY CREATED_AT", (a, rid))

    def set_round(a, rid, status, **kw):
        q(f"UPDATE {FW}.LAB_ROUNDS SET STATUS = %s{''.join(f', {k} = %s' for k in kw)} WHERE AGENT_ID = %s AND ROUND_ID = %s",
          (status, *kw.values(), a, rid))

    def create_versions(a, rid, job):
        """Create the round's tool warehouses, any combined semantic-view copies, and one committed agent version per variant."""
        vname, spec, _ = prod_version(a)
        briefs = {x_["BRIEF_ID"]: x_ for x_ in accepted_briefs(a)}
        for v in round_variants(a, rid):
            if v["VERSION_NAME"]:
                continue
            patch, notes = bundle_patch(a, spec, [briefs[i] for i in (jv(v["BUNDLE"]) or []) if i in briefs], rid, v["NAME"])
            patch = with_model(patch, v["MODEL"])
            q(f"UPDATE {FW}.VARIANTS SET PATCH = PARSE_JSON(%s), NOTE = %s WHERE AGENT_ID = %s AND VARIANT_ID = %s",
              (json.dumps(patch), "; ".join(notes) or None, a, v["VARIANT_ID"]))
            job["log"].append(f"{v['NAME']}: committing version")
            r = jv(next(iter(q1(f"CALL {FW}.CREATE_VARIANT_VERSION(%s, %s)", (a, v["VARIANT_ID"])).values())))
            if not (r or {}).get("ok"):
                raise RuntimeError(f"{v['NAME']}: {(r or {}).get('error')}")

    def start_eval(a, v, dv):
        cm = x.custom_metrics(a, v["ALIAS"], v.get("VERSION_NAME")) or None   # promoted flywheel judges, for this version
        r = jv(next(iter(q1(f"CALL {FW}.START_EVAL(%s, %s, %s, %s, %s)", (a, v["ALIAS"], dv, v["VARIANT_ID"], cm)).values())))
        if not (r or {}).get("ok"):
            raise RuntimeError(f"{v['NAME']}: {(r or {}).get('error')}")
        return r

    def launch_job(a, rid):
        """Background: create every variant's version, then start every variant's eval run at once."""
        def work(job):
            set_round(a, rid, "creating")
            create_versions(a, rid, job)
            rd = q1(f"SELECT DATASET_VERSION FROM {FW}.LAB_ROUNDS WHERE AGENT_ID = %s AND ROUND_ID = %s", (a, rid))
            started = []
            for v in round_variants(a, rid):
                if v["ALIAS"] and not v["EVAL_RUN"]:
                    job["log"].append(f"{v['NAME']}: starting eval run")
                    started.append(start_eval(a, v, rd["DATASET_VERSION"])["run_name"])
            # variants are only comparable to production on the same eval-set version: run production on it too if it
            # has no run there yet (the same rule as RUN_VARIANTS)
            b = ensure_baseline(a, rd["DATASET_VERSION"])
            if b:
                job["log"].append(f"baseline: production on eval set v{rd['DATASET_VERSION']} ({b})")
                started.append(b)
            set_round(a, rid, "running")
            return {"started": started}
        return x.background("lab_launch", work, round_id=rid, agent=a)

    def ensure_baseline(a, dv):
        """Start the production alias on eval-set version dv unless it already has a run there; returns the run name."""
        _, _, pa = prod_version(a)
        have = (q1(f"""SELECT COUNT(*) AS N FROM {FW}.RUNS WHERE AGENT_ID = %s AND ALIAS = %s AND DATASET_VERSION = %s
                       AND STATUS <> 'FAILED'""", (a, pa.upper(), dv)) or {}).get("N", 0)
        if have:
            return None
        return start_eval(a, {"ALIAS": pa, "NAME": "baseline", "VARIANT_ID": None}, dv)["run_name"]

    @app.post("/api/lab/{rid}/launch")
    def lab_launch(rid: str, agent: str = None):
        """Retry entry point: finish creating versions and start any run not started yet."""
        a = A(agent)
        if not re.match(r"^L[0-9]+$", rid):
            raise HTTPException(400, "bad round id")
        return launch_job(a, rid)

    COMPUTE_LOCK = threading.Lock()
    CHECKED = {}  # (agent, round) -> last automatic check time

    def judged_once(a, run):
        """A judging job for this run has finished: leftover gaps are traces the judges could not score, not work in flight."""
        j = x.JOBS.get(x.EVAL_JUDGING.get((a, run)) or "")
        return bool(j) and j["status"] != "RUNNING"

    def compute_round(a, rid, log=None):
        """Link records, refresh billed credits and the frontier, judge finished runs, mark the round done when all are in."""
        with COMPUTE_LOCK:
            r = jv(next(iter(q1(f"CALL {FW}.COMPUTE(%s)", (a,)).values())))
            judged = []
            for v in qs(f"""SELECT v.EVAL_RUN FROM {FW}.VARIANTS v JOIN {FW}.RUNS ru ON ru.AGENT_ID = v.AGENT_ID AND ru.RUN_NAME = v.EVAL_RUN
                            WHERE v.AGENT_ID = %s AND v.ROUND_ID = %s AND ru.STATUS = 'COMPLETED'""", (a, rid)):
                if x.run_judge_gaps(a, v["EVAL_RUN"]):
                    if log is not None:
                        log.append(f"judging {v['EVAL_RUN']}")
                    x.judge_eval_run(a, v["EVAL_RUN"])
                    judged.append(v["EVAL_RUN"])
            left = (q1(f"""SELECT COUNT(*) AS N FROM {FW}.VARIANTS v LEFT JOIN {FW}.RUNS ru ON ru.AGENT_ID = v.AGENT_ID AND ru.RUN_NAME = v.EVAL_RUN
                           WHERE v.AGENT_ID = %s AND v.ROUND_ID = %s AND (v.EVAL_RUN IS NULL OR ru.STATUS = 'STARTED')""", (a, rid)) or {}).get("N", 1)
            ran = [v["EVAL_RUN"] for v in qs(f"""SELECT v.EVAL_RUN FROM {FW}.VARIANTS v WHERE v.AGENT_ID = %s AND v.ROUND_ID = %s
                                                  AND v.EVAL_RUN IS NOT NULL""", (a, rid))]
            missing = x.run_judge_gaps_many(a, ran)
            gaps = [r_ for r_ in ran if missing.get(r_) and not judged_once(a, r_)]
            st = q1(f"SELECT STATUS FROM {FW}.LAB_ROUNDS WHERE AGENT_ID = %s AND ROUND_ID = %s", (a, rid)) or {}
            if not left and not gaps and st.get("STATUS") in ("running", "piloting", "versions_created"):
                set_round(a, rid, "done")
            CHECKED[(a, rid)] = time.time()
            return {**(r or {}), "judging": judged}

    def poller():
        """Check running rounds every 90 s so results land without anyone pressing a button."""
        while True:
            time.sleep(90)
            try:
                for r in qs(f"SELECT AGENT_ID, ROUND_ID FROM {FW}.LAB_ROUNDS WHERE STATUS IN ('running', 'piloting')"):
                    compute_round(r["AGENT_ID"], r["ROUND_ID"])
            except Exception as e:  # keep polling; the next pass retries
                print(f"lab poller: {type(e).__name__}: {str(e)[:500]}", flush=True)

    threading.Thread(target=poller, daemon=True, name="lab-poller").start()

    def variant_row(a, vid):
        v = q1(f"SELECT * FROM {FW}.VARIANTS WHERE AGENT_ID = %s AND VARIANT_ID = %s", (a, vid))
        if not v or not v["VERSION_NAME"]:
            raise HTTPException(404, "variant has no committed version")
        return v

    def deploy_spec(a, v):
        _, prod_spec, _ = prod_version(a)
        spec = jv(v["SPEC"]) or {}
        return merge(spec, warehouse_restore(spec, prod_spec)), warehouse_restore(spec, prod_spec)

    @app.get("/api/lab/variant/{vid}/export")
    def lab_export(vid: str, agent: str = None):
        """The variant's agent spec as it would run in production (production's tool warehouses), plus SQL to apply it."""
        a = A(agent)
        v = variant_row(a, vid)
        spec, _ = deploy_spec(a, v)
        body = json.dumps(spec, indent=2)
        # semantic views the variant changed (copies with accepted edits): ship their DDL ahead of the agent spec
        _, prod_spec, _ = prod_version(a)
        prod_svs = set(sv_tools(prod_spec).values())
        changed = []
        for tool, sv in sv_tools(spec).items():
            if sv and sv not in prod_svs and fqn_ok(sv):
                orig = sv_tools(prod_spec).get(tool)
                ddl = re.sub(r"^\s*create\s+(or\s+replace\s+)?semantic\s+view\s+\S+", f"create or replace semantic view {sv}",
                             ddl_of(sv, fresh=True), count=1, flags=re.I)  # GET_DDL leaves the name unqualified
                changed.append({"tool": tool, "view": sv, "replaces": orig, "ddl": ddl.rstrip().rstrip(";") + ";"})
        sv_sql = "".join(f"-- semantic view for tool {c['tool']}: edited copy of {c['replaces']}\n{c['ddl']}\n\n" for c in changed)
        sql = (f"-- {v['NAME']} (tested as {a}!{v['ALIAS']}, {v['VERSION_NAME']}, eval run {v['EVAL_RUN']})\n\n"
               + sv_sql +
               f"ALTER AGENT {a} ADD LIVE VERSION FROM LAST;\n"
               f"ALTER AGENT {a} MODIFY LIVE VERSION SET SPECIFICATION = $$\n{body}\n$$;\n"
               f"ALTER AGENT {a} COMMIT COMMENT = 'from flywheel experiment {v['NAME']}';\n"
               f"-- then: ALTER AGENT {a} SET DEFAULT_VERSION = '<the new VERSION$n>';\n")
        views = sorted({r.get("semantic_view") for r in (spec.get("tool_resources") or {}).values() if (r or {}).get("semantic_view")})
        return {"name": v["NAME"], "alias": v["ALIAS"], "version": v["VERSION_NAME"], "spec": spec, "sql": sql, "semantic_views": views,
                "changed_views": changed, "views_sql": sv_sql}

    def set_production(a, alias, version):
        if not re.match(r"^VERSION\$[0-9]+$", version or "") or not re.match(r"^[A-Za-z0-9_]+$", alias or ""):
            raise HTTPException(400, "bad version or alias")
        q(f"ALTER AGENT {a} SET DEFAULT_VERSION = '{version}'")
        q(f"UPDATE {FW}.AGENTS SET PROD_ALIAS = %s, DEFAULT_VERSION = %s WHERE AGENT_ID = %s", (alias, version, a))
        q(f"UPDATE {FW}.AGENT_VERSIONS SET IS_DEFAULT = (VERSION_NAME = %s) WHERE AGENT_ID = %s", (version, a))

    @app.post("/api/lab/variant/{vid}/promote")
    def lab_promote(vid: str, confirm: bool = False, agent: str = None):
        """Make a tested variant production: commit its spec on production's tool warehouses (reusing the tested version
        when nothing changes), set it as the agent's default version and as the flywheel's production alias."""
        a = A(agent)
        if not re.match(r"^[A-Z0-9_$]+\.[A-Z0-9_$]+\.[A-Z0-9_$]+$", a):
            raise HTTPException(400, "agent id must be an unquoted DB.SCHEMA.NAME")
        v = variant_row(a, vid)
        _, restore = deploy_spec(a, v)
        pa = x.prod_alias(a)
        d0 = q1(f"SELECT DEFAULT_VERSION FROM {FW}.AGENTS WHERE AGENT_ID = %s", (a,)) or {}
        plan = {"variant": v["NAME"], "from_alias": pa, "from_default": d0.get("DEFAULT_VERSION"),
                "new_version": bool(restore), "to_alias": v["ALIAS"] if not restore else None, "to_version": v["VERSION_NAME"] if not restore else None,
                "note": ("It ran on a lab warehouse, so it is committed again as a new version on production's warehouse (same spec otherwise)."
                         if restore else "Its spec already uses production's warehouses, so the tested version itself becomes production.")}
        if not confirm:
            return {"plan": plan}
        if restore:
            n = (q1(f"SELECT COUNT(*) AS N FROM {FW}.PROMOTIONS WHERE AGENT_ID = %s", (a,)) or {}).get("N", 0)
            pid = f"P{int(n) + 1}"
            q(f"""INSERT INTO {FW}.VARIANTS (AGENT_ID, NAME, BASE_VERSION, PATCH, STATUS, ROUND_ID, MODEL, BUNDLE, NOTE)
                  SELECT %s, %s, %s, PARSE_JSON(%s), 'drafted', %s, %s, PARSE_JSON(%s), %s""",
              (a, v["NAME"], v["VERSION_NAME"], json.dumps(restore), pid, v["MODEL"], json.dumps(jv(v["BUNDLE"]) or []),
               f"promotion of {v['ALIAS']} onto production's warehouses"))
            nv = q1(f"SELECT VARIANT_ID FROM {FW}.VARIANTS WHERE AGENT_ID = %s AND ROUND_ID = %s ORDER BY CREATED_AT DESC LIMIT 1", (a, pid))
            r = jv(next(iter(q1(f"CALL {FW}.CREATE_VARIANT_VERSION(%s, %s)", (a, nv["VARIANT_ID"])).values())))
            if not (r or {}).get("ok"):
                raise HTTPException(400, f"could not commit the production version: {(r or {}).get('error')}")
            alias, version = r["alias"], r["version_name"]
        else:
            alias, version = v["ALIAS"], v["VERSION_NAME"]
        set_production(a, alias, version)
        q(f"""INSERT INTO {FW}.PROMOTIONS (AGENT_ID, VARIANT_ID, FROM_ALIAS, FROM_DEFAULT, TO_ALIAS, TO_VERSION, EVAL_RUN)
              SELECT %s, %s, %s, %s, %s, %s, %s""", (a, vid, pa, d0.get("DEFAULT_VERSION"), alias, version, v["EVAL_RUN"]))
        return {"ok": True, "alias": alias, "version": version, "from_alias": pa}

    @app.post("/api/lab/rollback")
    def lab_rollback(confirm: bool = False, agent: str = None):
        """Undo the latest promotion: the previous production alias and default version come back."""
        a = A(agent)
        p = q1(f"SELECT * FROM {FW}.PROMOTIONS WHERE AGENT_ID = %s AND ROLLED_BACK_AT IS NULL ORDER BY CREATED_AT DESC LIMIT 1", (a,))
        if not p:
            raise HTTPException(400, "nothing to roll back")
        if not confirm:
            return {"plan": {"from_alias": p["TO_ALIAS"], "to_alias": p["FROM_ALIAS"], "to_version": p["FROM_DEFAULT"]}}
        set_production(a, p["FROM_ALIAS"], p["FROM_DEFAULT"])
        q(f"UPDATE {FW}.PROMOTIONS SET ROLLED_BACK_AT = CURRENT_TIMESTAMP() WHERE AGENT_ID = %s AND PROMOTION_ID = %s", (a, p["PROMOTION_ID"]))
        return {"ok": True, "alias": p["FROM_ALIAS"], "version": p["FROM_DEFAULT"]}

    @app.post("/api/lab/{rid}/teardown")
    def lab_teardown(rid: str, confirm: bool = False, agent: str = None):
        """Drop the round's lab warehouses (after billing is in). Without confirm=true, only lists them."""
        if not re.match(r"^L[0-9]+$", rid or ""):
            raise HTTPException(400, "round id must look like L3")
        a = A(agent)
        rd = q1(f"SELECT WAREHOUSES FROM {FW}.LAB_ROUNDS WHERE AGENT_ID = %s AND ROUND_ID = %s", (a, rid))
        whs = [w for w in (jv((rd or {}).get("WAREHOUSES")) or []) if re.match(rf"^FLYWHEEL_LAB_{rid}_[A-Z0-9_]+$", w)]
        cur = x.conn().cursor()
        try:
            cur.execute(f"SHOW WAREHOUSES LIKE 'FLYWHEEL_LAB_{rid}_%'")
            existing = {r[0] for r in cur.fetchall()}
        finally:
            cur.close()
        whs = [w for w in whs if w in existing]
        if not confirm:
            return {"warehouses": whs, "note": "pass confirm=true to drop these; agent versions, eval runs and results stay"}
        for w in whs:
            q(f"DROP WAREHOUSE IF EXISTS {w}")
        set_round(a, rid, "torn_down")
        return {"dropped": whs}
