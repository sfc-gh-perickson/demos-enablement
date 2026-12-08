"""Production: are we answering production well (reference-free judges over production traces)."""

from common import Routes, A, FW, jv, qs, setting, trace_scope
from routes.evalset import alias_sql, eval_set_status, judge_labels, pass_threshold, prod_alias, scope_aliases
from routes.judges import judges

router = Routes()


# ------------------------------------------------------------------ production (step 4: are we answering production well?)
# Reference-free judges score every production answer with no expected answer. "Good" = score >= correct_threshold,
# the same bar the eval set uses for answer correctness. Under-tested = the concept has fewer than `under_tested_max`
# questions in the current eval-set version.
def concept_eval_counts(a):
    es = eval_set_status(a, scope_aliases(a, "prod"))
    return {cid: (c or {}).get("questions", 0) for cid, c in es["concepts"].items()}, es


def prod_judged(a, versions="prod"):
    """Production traces of the scoped versions with persona, business concepts and every active judge's score + reason."""
    evalonly = trace_scope(a)["scope"] != "all"   # V_TRACES then labels the in-scope eval runs SOURCE = 'PROD'
    tf, tfp = alias_sql("t.ALIAS", scope_aliases(a, versions))
    rows = qs(f"""SELECT t.REQUEST_ID, LEFT(t.QUESTION, 400) AS QUESTION, t.START_TS, t.START_TS::DATE AS DAY, t.ALIAS,
                         p.PERSONA_ID, pp.NAME AS PERSONA, p.METHOD AS PERSONA_METHOD,
                         ARRAY_UNIQUE_AGG(IFF(k.LAYER = 'business', m.CONCEPT_ID, NULL)) AS CONCEPTS
                  FROM {FW}.V_TRACES t
                  LEFT JOIN {FW}.TRACE_PERSONA p ON p.AGENT_ID = t.AGENT_ID AND p.REQUEST_ID = t.REQUEST_ID
                  LEFT JOIN {FW}.PERSONAS pp ON pp.AGENT_ID = p.AGENT_ID AND pp.PERSONA_ID = p.PERSONA_ID
                  -- eval runs: every run of a question asks the same thing, so also use the eval-set row's concepts
                  -- (rows are resolved once; most run traces never are)
                  LEFT JOIN {FW}.RUN_RESULTS rr ON t.RUN_NAME IS NOT NULL AND rr.AGENT_ID = t.AGENT_ID AND rr.REQUEST_ID = t.REQUEST_ID
                  LEFT JOIN {FW}.CONCEPT_MAP m ON m.AGENT_ID = t.AGENT_ID
                       AND ((m.SOURCE = 'TRACE' AND m.SOURCE_ID = t.REQUEST_ID) OR (m.SOURCE = 'EVAL_ROW' AND m.SOURCE_ID = rr.ROW_ID::STRING))
                  LEFT JOIN {FW}.CONCEPTS k ON k.AGENT_ID = m.AGENT_ID AND k.CONCEPT_ID = m.CONCEPT_ID
                  WHERE t.AGENT_ID = %s AND t.SOURCE = 'PROD' AND t.QUESTION IS NOT NULL{tf}
                  GROUP BY 1, 2, 3, 4, 5, 6, 7, 8""", (a, *tfp))
    sc = {}
    if not evalonly:
        score_sql = f"""SELECT s.REQUEST_ID, s.METRIC, s.SCORE, s.REASON, s.JUDGE_VERSION_ID FROM {FW}.SCORES s
                    JOIN {FW}.V_ACTIVE_JUDGES j ON j.AGENT_ID = s.AGENT_ID AND j.JUDGE_VERSION_ID = s.JUDGE_VERSION_ID AND j.TIER = 'B'
                    JOIN {FW}.METRICS mt ON mt.AGENT_ID = s.AGENT_ID AND mt.METRIC = s.METRIC AND mt.ENABLED
                    WHERE s.AGENT_ID = %s"""
    else:   # eval runs were scored as they ran, often by an older version: use the active version, else the newest one that scored it
        score_sql = f"""SELECT s.REQUEST_ID, s.METRIC, s.SCORE, s.REASON, s.JUDGE_VERSION_ID FROM {FW}.SCORES s
                    JOIN {FW}.JUDGE_VERSIONS v ON v.AGENT_ID = s.AGENT_ID AND v.JUDGE_VERSION_ID = s.JUDGE_VERSION_ID
                    JOIN {FW}.V_ACTIVE_JUDGES j ON j.AGENT_ID = s.AGENT_ID AND j.METRIC = s.METRIC AND j.TIER = 'B'
                    JOIN {FW}.METRICS mt ON mt.AGENT_ID = s.AGENT_ID AND mt.METRIC = s.METRIC AND mt.ENABLED
                    WHERE s.AGENT_ID = %s
                    QUALIFY ROW_NUMBER() OVER (PARTITION BY s.REQUEST_ID, s.METRIC
                            ORDER BY IFF(s.JUDGE_VERSION_ID = j.JUDGE_VERSION_ID, 0, 1), v.VERSION_NO DESC) = 1"""
    for r in qs(score_sql, (a,)):
        sc.setdefault(r["REQUEST_ID"], {})[r["METRIC"]] = {"score": r["SCORE"], "reason": r["REASON"], "version": r["JUDGE_VERSION_ID"]}
    for r in rows:
        r["CONCEPTS"] = [c for c in (jv(r["CONCEPTS"]) or []) if c]
        r["JUDGES"] = sc.get(r["REQUEST_ID"], {})
    return rows


def judged_ok(r, thr):
    v = (r["JUDGES"].get("answer_correctness_rf") or {}).get("score")
    return None if v is None else float(v) >= thr


@router.get("/api/production")
def production(agent: str = None, versions: str = "prod"):
    a = A(agent)
    scope = trace_scope(a)
    thr = pass_threshold(a)
    under = int(setting(a, "under_tested_max") or 2)
    rows = prod_judged(a, versions)
    evq, es = concept_eval_counts(a)
    names = {c["CONCEPT_ID"]: c["NAME"] for c in qs(f"SELECT CONCEPT_ID, NAME FROM {FW}.CONCEPTS WHERE AGENT_ID = %s", (a,))}
    labels = judge_labels(a)
    jm = judges(a)
    def agg(group_rows):
        j = [r for r in group_rows if judged_ok(r, thr) is not None]
        return {"questions": len(group_rows), "judged": len(j), "correct": sum(1 for r in j if judged_ok(r, thr))}
    by_judge = []
    for jj in jm["judges"]:
        if not jj["ENABLED"]:
            continue
        vals = [float(r["JUDGES"][jj["METRIC"]]["score"]) for r in rows if jj["METRIC"] in r["JUDGES"] and r["JUDGES"][jj["METRIC"]]["score"] is not None]
        cal = (jj["ACTIVE"] or {}).get("CALIBRATION") or {}
        by_judge.append({"metric": jj["METRIC"], "label": jj["LABEL"], "scored": len(vals), "good": sum(1 for v in vals if v >= thr),
                         "trusted": (jj["ACTIVE"] or {}).get("STATUS") == "FROZEN", "kappa": cal.get("kappa"), "mae": cal.get("mae")})
    concepts = {}
    for r in rows:
        for c in r["CONCEPTS"] or ["(no concept)"]:
            concepts.setdefault(c, []).append(r)
    by_concept = sorted([{"concept_id": c, "name": names.get(c, c), "eval_questions": evq.get(c, 0),
                          "under_tested": evq.get(c, 0) <= under, **agg(v)} for c, v in concepts.items()],
                        key=lambda x: (-(x["judged"] - x["correct"]), -x["questions"]))
    personas = {}
    for r in rows:
        personas.setdefault((r["PERSONA_ID"] or "unknown", r["PERSONA"] or "Unknown"), []).append(r)
    by_persona = sorted([{"persona_id": k[0], "name": k[1], **agg(v)} for k, v in personas.items()], key=lambda x: -x["questions"])
    days = {}
    for r in rows:
        days.setdefault(str(r["DAY"]), []).append(r)
    by_day = [{"day": d, **agg(v)} for d, v in sorted(days.items())]
    cands = review_candidates(a, rows=rows, thr=thr, under=under, evq=evq)
    return {"prod_alias": prod_alias(a), "threshold": thr, "under_tested_max": under, "total": agg(rows), "by_judge": by_judge,
            "by_concept": by_concept, "by_persona": by_persona, "by_day": by_day, "to_review": len(cands),
            "eval_version": es["current"]["version"], "labels": labels, "scope": scope}


@router.get("/api/production/questions")
def production_questions(agent: str = None, concept: str = None, persona: str = None, only_bad: bool = False):
    a = A(agent)
    thr = pass_threshold(a)
    rows = prod_judged(a)
    if concept:
        rows = [r for r in rows if concept in r["CONCEPTS"] or (concept == "(no concept)" and not r["CONCEPTS"])]
    if persona:
        rows = [r for r in rows if (r["PERSONA_ID"] or "unknown") == persona]
    if only_bad:
        rows = [r for r in rows if judged_ok(r, thr) is False]
    rows.sort(key=lambda r: (judged_ok(r, thr) is not False, str(r["START_TS"])), reverse=False)
    return {"rows": rows[:100], "threshold": thr, "labels": judge_labels(a)}


def review_candidates(a, rows=None, thr=None, under=None, evq=None):
    """Production questions judged not correct whose concepts the eval set does not cover, or covers with <= `under`
    questions, and that nobody has drafted or dismissed yet."""
    thr = thr if thr is not None else pass_threshold(a)
    if under is None:
        under = int(setting(a, "under_tested_max") or 2)
    rows = rows if rows is not None else prod_judged(a)
    if evq is None:
        evq, _ = concept_eval_counts(a)
    seen = set()
    for r in qs(f"SELECT SOURCE_REQUESTS FROM {FW}.SUGGESTED_QUESTIONS WHERE AGENT_ID = %s AND REASON = 'PROD_LOW'", (a,)):
        seen.update(jv(r["SOURCE_REQUESTS"]) or [])
    out = []
    for r in rows:
        if judged_ok(r, thr) is not False or r["REQUEST_ID"] in seen:
            continue
        weak = [c for c in r["CONCEPTS"] if evq.get(c, 0) <= under]
        if r["CONCEPTS"] and not weak:
            continue
        out.append({**r, "WEAK_CONCEPTS": [{"concept_id": c, "eval_questions": evq.get(c, 0)} for c in (weak or [])]})
    return out


def register(app):
    router.register(app)
