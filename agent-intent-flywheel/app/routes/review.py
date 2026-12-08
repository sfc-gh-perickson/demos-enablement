"""Suggestions, context review, the review queue (drafted expected answers), the loop summary and review queues."""
import json
import uuid

from fastapi import HTTPException
from pydantic import BaseModel

import rosql
from common import Routes, A, CONN_NAME, DB, FW, SCHEMA, background, call_if_exists, conn, jv, q, q1, qs, setting
from routes.evalset import eval_set_status, judge_labels, pass_threshold, prod_alias, scope_aliases
from routes.personas import persona_matrix, prod_question_rows
from routes.judges import judges
from routes.production import review_candidates

router = Routes()


class Suggest(BaseModel):
    n: int = 3
    concept_id: str = None


@router.post("/api/suggestions/generate")
def suggestions_generate(b: Suggest, agent: str = None):
    """Draft eval questions for untested concepts: SUGGEST_QUESTIONS writes the questions, then Cortex Code works out each
    expected answer from the governed SQL (the same drafter as 'Draft expected answer')."""
    a = A(agent)

    def work(job):
        job["log"].append("choosing untested concepts and writing questions")
        r = q1(f"CALL {FW}.SUGGEST_QUESTIONS(%s, %s, %s, NULL, FALSE)", (a, max(1, min(b.n, 10)), b.concept_id))
        res = jv(list(r.values())[0]) if r else {}
        made = (res or {}).get("suggested") or []
        if not made:
            return {"suggested": 0, "note": "every concept is already tested and none scores low; nothing to draft"}
        ok = 0
        for i, s in enumerate(made):
            job["log"].append(f"{i + 1}/{len(made)} {s['concept_id']}: drafting the expected answer with Cortex Code")
            d = coco_draft(a, s.get("question") or "", s.get("examples") or "", lambda m: job["log"].append(str(m)[:200]))
            ok += bool(d.get("ok"))
            q(f"""UPDATE {FW}.SUGGESTED_QUESTIONS SET DRAFT = PARSE_JSON(%s), QUESTION = COALESCE(%s, QUESTION), STATUS = %s
                  WHERE AGENT_ID = %s AND SUGGESTION_ID = %s""",
              (json.dumps(d, default=str), d.get("question"), "suggested" if d.get("ok") else "failed", a, s["suggestion_id"]))
        return {"suggested": len(made), "drafted": ok}

    return background("suggest", work, agent_id=a, concept_id=b.concept_id)


class AcceptNote(BaseModel):
    note: str = None


@router.post("/api/suggestions/{suggestion_id}/accept")
def suggestion_accept(suggestion_id: str, b: AcceptNote = None, agent: str = None):
    a = A(agent)
    r = q1(f"CALL {FW}.ACCEPT_SUGGESTIONS(%s, PARSE_JSON(%s), %s)", (a, json.dumps([suggestion_id]), (b and b.note) or None))
    res = next(iter(r.values()), {}) if r else {}
    return res if isinstance(res, dict) else json.loads(res)


@router.post("/api/suggestions/{suggestion_id}/dismiss")
def suggestion_dismiss(suggestion_id: str, agent: str = None):
    a = A(agent)
    q(f"UPDATE {FW}.SUGGESTED_QUESTIONS SET STATUS = 'dismissed', REVIEWED_AT = CURRENT_TIMESTAMP() "
      f"WHERE AGENT_ID = %s AND SUGGESTION_ID = %s AND STATUS = 'suggested'", (a, suggestion_id))
    return {"ok": True}


# ------------------------------------------------------------------ context (drafted -> confirmed)
CTX = {"personas": ("PERSONAS", "PERSONA_ID"), "taxonomy": ("TAXONOMY", "TOPIC_ID"),
       "rules": ("BUSINESS_RULES", "RULE_ID"), "out_of_scope": ("OUT_OF_SCOPE", "OOS_ID")}


@router.get("/api/context")
def context(agent: str = None):
    a = A(agent)
    out = {k: qs(f"SELECT * FROM {FW}.{t} WHERE AGENT_ID = %s ORDER BY {pk}", (a,)) for k, (t, pk) in CTX.items()}
    out["versions"] = qs(f"SELECT VERSION_NAME, ALIAS, ALIASES, IS_DEFAULT, CREATED_ON, ORIGIN, COMMENT FROM {FW}.AGENT_VERSIONS "
                         f"WHERE AGENT_ID = %s ORDER BY CREATED_ON", (a,))
    out["tools"] = qs(f"SELECT VERSION_NAME, TOOL_NAME, TOOL_TYPE, RESOURCE_FQN, DESCRIPTION FROM {FW}.TOOLS WHERE AGENT_ID = %s",
                      (a,))
    out["settings"] = qs(f"SELECT KEY, VALUE, NOTE FROM {FW}.V_SETTINGS WHERE AGENT_ID = %s ORDER BY KEY", (a,))
    return out


class Decision(BaseModel):
    decision: str            # confirmed | rejected | approved | merged | label value
    comment: str | None = None
    payload: dict | None = None


def review_log(a, otype, oid, d: Decision):
    q(f"INSERT INTO {FW}.REVIEWS (AGENT_ID, OBJECT_TYPE, OBJECT_ID, DECISION, COMMENT, PAYLOAD) "
      f"SELECT %s, %s, %s, %s, %s, PARSE_JSON(%s)", (a, otype, oid, d.decision, d.comment, json.dumps(d.payload or {})))


@router.post("/api/context/{kind}/{obj_id}")
def context_review(kind: str, obj_id: str, d: Decision, agent: str = None):
    if kind not in CTX or d.decision not in ("confirmed", "rejected", "drafted"):
        raise HTTPException(400, "bad kind or decision")
    a = A(agent)
    t, pk = CTX[kind]
    q(f"UPDATE {FW}.{t} SET STATUS = %s, UPDATED_AT = CURRENT_TIMESTAMP() WHERE AGENT_ID = %s AND {pk} = %s",
      (d.decision, a, obj_id))
    review_log(a, f"context.{kind}", obj_id, d)
    return {"ok": True}


# ------------------------------------------------------------------ review queue (step 5)


@router.get("/api/review-queue")
def review_queue(agent: str = None):
    a = A(agent)
    names = {c["CONCEPT_ID"]: c["NAME"] for c in qs(f"SELECT CONCEPT_ID, NAME FROM {FW}.CONCEPTS WHERE AGENT_ID = %s", (a,))}
    cands = review_candidates(a)
    for c in cands:
        for w in c["WEAK_CONCEPTS"]:
            w["name"] = names.get(w["concept_id"], w["concept_id"])
    sugg = qs(f"""SELECT s.*, c.NAME AS CONCEPT_NAME, pp.NAME AS PERSONA_NAME FROM {FW}.SUGGESTED_QUESTIONS s
                  LEFT JOIN {FW}.CONCEPTS c ON c.AGENT_ID = s.AGENT_ID AND c.CONCEPT_ID = s.CONCEPT_ID
                  LEFT JOIN {FW}.PERSONAS pp ON pp.AGENT_ID = s.AGENT_ID AND pp.PERSONA_ID = s.PERSONA_ID
                  WHERE s.AGENT_ID = %s AND s.STATUS IN ('suggested', 'approved', 'failed')
                  ORDER BY s.CREATED_AT DESC""", (a,))
    for x in sugg:
        x["DRAFT"] = jv(x["DRAFT"]); x["SOURCE_REQUESTS"] = jv(x["SOURCE_REQUESTS"]); x["REASON_DETAIL"] = jv(x["REASON_DETAIL"])
    es = eval_set_status(a, scope_aliases(a, "prod"))
    return {"candidates": cands, "to_review": [x for x in sugg if x["STATUS"] in ("suggested", "failed")],
            "approved": [x for x in sugg if x["STATUS"] == "approved"], "eval_version": es["current"]["version"],
            "eval_questions": es["current"]["questions"], "prod_alias": prod_alias(a), "threshold": pass_threshold(a),
            "labels": judge_labels(a)}


class DraftReq(BaseModel):
    request_id: str
    concept_id: str | None = None
    method: str = "cortex_code"   # cortex_code: Cortex Code explores and checks the data | quick: one generated query (DRAFT_ROW)




def run_ro(sql, limit):
    """Run one read-only SELECT with a row limit (raw cursor: the SQL may contain %). Returns (rows, truncated, error)."""
    sql = (sql or "").strip().rstrip(";")
    why = rosql.check(sql, verbs=("SELECT", "WITH"))
    if why:
        return [], False, why
    cur = conn().cursor()
    try:
        cur.execute(f"SELECT * FROM ({sql}) LIMIT {int(limit) + 1}", timeout=90)
        cols = [c[0] for c in cur.description]
        res = [dict(zip(cols, [None if v is None else str(v) for v in r])) for r in cur.fetchall()]
        return res[:limit], len(res) > limit, None
    except Exception as e:  # noqa: BLE001
        return [], False, str(e)[:800]
    finally:
        cur.close()


def coco_draft(a, question, trace_context, log):
    """Expected answer by Cortex Code: it reads the semantic view, runs and fixes read-only queries, checks the result.
    The final SQL is re-run here; the draft is only ok when it runs."""
    import coco
    def st(k, d=None):
        return setting(a, k, d)
    pa = prod_alias(a)
    import datetime as _dt   # module-level `datetime` is the class (from datetime import datetime)
    asof = st("eval_asof_date") or _dt.date.today().isoformat()
    limit = int(st("draft_sql_row_limit", 50))
    c = q1(f"""SELECT * FROM {FW}.V_VERSION_CONTEXT WHERE AGENT_ID = %s ORDER BY IFF(ALIAS = %s, 0, 1), VERSION_NAME DESC LIMIT 1""", (a, pa))
    if not c:
        return {"ok": False, "error": "no agent version context (run bootstrap)"}
    tools = [r["TOOL_NAME"] for r in qs(f"SELECT TOOL_NAME FROM {FW}.TOOLS WHERE AGENT_ID = %s AND VERSION_NAME = %s", (a, c["VERSION_NAME"]))]
    svs = [r["RESOURCE_FQN"] for r in qs(f"""SELECT DISTINCT RESOURCE_FQN FROM {FW}.TOOLS WHERE AGENT_ID = %s AND VERSION_NAME = %s
                                             AND RESOURCE_FQN IS NOT NULL""", (a, c["VERSION_NAME"]))]
    prompt = (f"Agent {a}, production version {c['VERSION_NAME']} ({pa}). As-of date for the eval set: {asof} "
              f"(turn relative dates in the question into absolute dates relative to it).\n"
              f"Semantic views the agent queries: {', '.join(svs) or '(none)'}\nTools: {', '.join(tools)}\n\n"
              f"AGENT INSTRUCTIONS:\n{c['INSTRUCTIONS']}\n\nBUSINESS RULES:\n{c['RULES_BLOCK']}\n\nOUT OF SCOPE:\n{c['OOS_BLOCK']}\n\n"
              f"NOT MODELED:\n{c['MISSING_BLOCK']}\n\nWHAT THE AGENT DID IN PRODUCTION (judged not correct; may be wrong):\n{trace_context}\n\n"
              f"QUESTION: {question}\n\nWork out the governed answer with read-only queries, check it, then return the structured result.")
    res = coco.suggest(prompt, connection=CONN_NAME, log=log, max_turns=30, schema=coco.DRAFT_SCHEMA, system=coco.DRAFT_SYSTEM)
    d = res.get("structured") or {}
    if not d:
        return {"ok": False, "error": res.get("error") or "Cortex Code returned no draft", "method": "cortex_code"}
    rows, truncated, err = [], False, None
    if d.get("answerable") and d.get("sql"):
        log("checking the final query")
        rows, truncated, err = run_ro(d["sql"], limit)
    inv = [{"tool_name": t, "tool_sequence": i + 1} for i, t in enumerate(x for x in (d.get("expected_tools") or []) if x in tools)]
    out = {"ok": not err, "method": "cortex_code", "question": d.get("question") or question, "asof_date": asof, "sql": d.get("sql") or "",
           "rows": rows, "truncated": truncated, "answerable": d.get("answerable"), "decline_reason": d.get("decline_reason"),
           "version_name": c["VERSION_NAME"], "checked": d.get("checked") or [], "caveats": d.get("caveats"),
           "session_id": res.get("session_id"), "turns": res.get("turns"),
           "ground_truth": {"ground_truth_output": d.get("ground_truth_output") or "", "ground_truth_invocations": inv}}
    if err:
        out["error"] = f"Cortex Code's final query did not run when re-checked: {err}"
    return out


@router.post("/api/review-queue/draft")
def review_draft(b: DraftReq, agent: str = None):
    """Turn a poorly answered production question into a draft eval row: the question as asked, with the expected answer
    from the governed SQL (DRAFT_ROW). Lands in 'To review'."""
    a = A(agent)
    t = q1(f"""SELECT t.QUESTION, LEFT(t.ANSWER, 1500) AS ANSWER, p.PERSONA_ID FROM {FW}.V_TRACES t
               LEFT JOIN {FW}.TRACE_PERSONA p ON p.AGENT_ID = t.AGENT_ID AND p.REQUEST_ID = t.REQUEST_ID
               WHERE t.AGENT_ID = %s AND t.REQUEST_ID = %s""", (a, b.request_id))
    if not t:
        raise HTTPException(404, "trace not found")
    sid = str(uuid.uuid4())

    def work(job):
        ctx = f"- Q: {t['QUESTION']}\n  Agent answered (judged not correct): {(t['ANSWER'] or '')[:600]}"
        if b.method == "quick":
            r = q(f"CALL {FW}.DRAFT_ROW(%s, %s, %s)", (a, t["QUESTION"], ctx))
            d = jv(list(r[0].values())[0]) if r else {}
            d = {**(d or {}), "method": "quick"}
        else:
            d = coco_draft(a, t["QUESTION"], ctx, lambda m: job["log"].append(str(m)[:200]))
        q(f"""INSERT INTO {FW}.SUGGESTED_QUESTIONS (AGENT_ID, SUGGESTION_ID, CONCEPT_ID, REASON, REASON_DETAIL, SOURCE_REQUESTS, QUESTION,
                                                        DRAFT, STATUS, PERSONA_ID)
              SELECT %s, %s, %s, 'PROD_LOW', PARSE_JSON(%s), PARSE_JSON(%s), %s, PARSE_JSON(%s), %s, %s""",
          (a, sid, b.concept_id or "(none)", json.dumps({"why": "answered poorly in production, concept under-tested"}),
           json.dumps([b.request_id]), (d or {}).get("question") or t["QUESTION"], json.dumps(d, default=str),
           "suggested" if (d or {}).get("ok") else "failed", t["PERSONA_ID"]))
        return {"suggestion_id": sid, "ok": bool((d or {}).get("ok"))}

    return background("draft", work, request_id=b.request_id, method=b.method)


@router.post("/api/review-queue/dismiss")
def review_dismiss(b: DraftReq, agent: str = None):
    """'Not a gap': remember the production question so it leaves the queue."""
    a = A(agent)
    q(f"""INSERT INTO {FW}.SUGGESTED_QUESTIONS (AGENT_ID, SUGGESTION_ID, CONCEPT_ID, REASON, SOURCE_REQUESTS, STATUS)
          SELECT %s, %s, %s, 'PROD_LOW', PARSE_JSON(%s), 'dismissed'""", (a, str(uuid.uuid4()), b.concept_id or "(none)", json.dumps([b.request_id])))
    return {"ok": True}


class ReviewDecision(BaseModel):
    decision: str            # approved | rejected | reopen


@router.post("/api/review-queue/{suggestion_id}")
def review_decide(suggestion_id: str, b: ReviewDecision, agent: str = None):
    a = A(agent)
    st = {"approved": "approved", "rejected": "dismissed", "reopen": "suggested"}.get(b.decision)
    if not st:
        raise HTTPException(400, "decision must be approved | rejected | reopen")
    if st == "approved":
        d = jv(q1(f"SELECT DRAFT FROM {FW}.SUGGESTED_QUESTIONS WHERE AGENT_ID = %s AND SUGGESTION_ID = %s", (a, suggestion_id)).get("DRAFT")) or {}
        if not d.get("ok") or not d.get("ground_truth"):
            raise HTTPException(400, "this draft has no expected answer yet, so it cannot join the eval set")
    q(f"""UPDATE {FW}.SUGGESTED_QUESTIONS SET STATUS = %s, REVIEWED_AT = CURRENT_TIMESTAMP()
          WHERE AGENT_ID = %s AND SUGGESTION_ID = %s AND STATUS IN ('suggested', 'approved', 'failed')""", (st, a, suggestion_id))
    return {"ok": True}


class DraftEdit(BaseModel):
    question: str
    expected: str


@router.post("/api/review-queue/{suggestion_id}/edit")
def review_edit(suggestion_id: str, b: DraftEdit, agent: str = None):
    """Reviewer edits the draft's question and expected answer before approving (ACCEPT_SUGGESTIONS reads DRAFT)."""
    a = A(agent)
    row = q1(f"SELECT DRAFT, STATUS FROM {FW}.SUGGESTED_QUESTIONS WHERE AGENT_ID = %s AND SUGGESTION_ID = %s", (a, suggestion_id))
    if not row:
        raise HTTPException(404, "draft not found")
    if row["STATUS"] not in ("suggested", "failed"):
        raise HTTPException(400, "only drafts waiting for review can be edited (undo the approval first)")
    if not b.question.strip() or not b.expected.strip():
        raise HTTPException(400, "question and expected answer are both required")
    d = jv(row["DRAFT"]) or {}
    gt = d.get("ground_truth") or {}
    d.update(question=b.question.strip(), ok=True, edited=True,
             ground_truth={**gt, "ground_truth_output": b.expected.strip()})
    q(f"""UPDATE {FW}.SUGGESTED_QUESTIONS SET QUESTION = %s, DRAFT = PARSE_JSON(%s), STATUS = 'suggested'
          WHERE AGENT_ID = %s AND SUGGESTION_ID = %s""", (b.question.strip(), json.dumps(d, default=str), a, suggestion_id))
    return {"ok": True}


# ------------------------------------------------------------------ the loop (How it works)
def improve_counts(a):
    """Agent-improvement loop: Cortex Code suggestions by status, experiment variants tested, promotions."""
    b = {r["STATUS"]: r["N"] for r in qs(f"SELECT STATUS, COUNT(*) AS N FROM {FW}.BRIEFS WHERE AGENT_ID = %s AND SOURCE = 'COCO' GROUP BY 1", (a,))}
    v = q1(f"""SELECT COUNT(*) AS N, COUNT_IF(f.IS_PARETO) AS FRONTIER FROM {FW}.VARIANTS v
               LEFT JOIN {FW}.FRONTIER f ON f.AGENT_ID = v.AGENT_ID AND f.RUN_NAME = v.EVAL_RUN
               WHERE v.AGENT_ID = %s AND v.EVAL_RUN IS NOT NULL""", (a,)) or {}
    p = q1(f"SELECT COUNT_IF(ROLLED_BACK_AT IS NULL) AS N, MAX_BY(TO_ALIAS, CREATED_AT) AS LAST FROM {FW}.PROMOTIONS WHERE AGENT_ID = %s", (a,)) or {}
    return {"drafted": b.get("drafted", 0), "accepted": b.get("accepted", 0), "rejected": b.get("rejected", 0),
            "tested": v.get("N") or 0, "frontier": v.get("FRONTIER") or 0, "promotions": p.get("N") or 0, "last_promoted": p.get("LAST")}


@router.get("/api/loop")
def loop_summary(agent: str = None):
    """Live numbers for each stage of the story, from the same sources as the pages they link to."""
    a = A(agent)
    thr = pass_threshold(a)
    rows = prod_question_rows(a)
    m = persona_matrix(a)
    es = eval_set_status(a, scope_aliases(a, "prod"))
    pa = prod_alias(a)
    prod_v = next((v for v in es["versions"] if v["alias"] == pa), None)
    concepts = qs(f"""SELECT COUNT(*) AS N, COUNT_IF(PROD_TRACES > 0) AS ASKED, COUNT_IF(PROD_TRACES > 0 AND COALESCE(EVAL_ROWS, 0) = 0) AS UNTESTED
                      FROM {FW}.COVERAGE c JOIN {FW}.CONCEPTS k ON k.AGENT_ID = c.AGENT_ID AND k.CONCEPT_ID = c.CONCEPT_ID
                      WHERE c.AGENT_ID = %s AND k.LAYER = 'business' AND k.STATUS <> 'retired'""", (a,))
    concepts = concepts[0] if concepts else {}
    judged = [r for r in rows if r["RF"] is not None]
    sugg = q1(f"SELECT COUNT_IF(STATUS = 'suggested') AS N FROM {FW}.SUGGESTED_QUESTIONS WHERE AGENT_ID = %s", (a,)).get("N", 0)
    jm = judges(a)
    trust = [{"metric": j["METRIC"], "label": j["LABEL"], "status": (j["ACTIVE"] or {}).get("STATUS"),
              "kappa": ((j["ACTIVE"] or {}).get("CALIBRATION") or {}).get("kappa"),
              "band_agreement": ((j["ACTIVE"] or {}).get("CALIBRATION") or {}).get("band_agreement"),
              "mae": ((j["ACTIVE"] or {}).get("CALIBRATION") or {}).get("mae"),
              "labels": (j["LABELS"] or {}).get("HUMAN", 0) + (j["LABELS"] or {}).get("TIER_A", 0)} for j in jm["judges"] if j["ENABLED"]]
    return {
        "personas": {"n": len(m["rows"]) - (1 if m["rows"] and m["rows"][-1]["id"] == "unknown" else 0), "prod_questions": len(rows),
                     "known": sum(1 for r in rows if r["METHOD"] in ("SIM", "USER_MAP")),
                     "inferred": sum(1 for r in rows if r["METHOD"] == "INFERRED"), "gaps": m["gaps"],
                     "cells_asked": sum(1 for c in m["cells"] if c["prod"])},
        "concepts": {"n": concepts.get("N", 0), "asked": concepts.get("ASKED", 0), "untested": concepts.get("UNTESTED", 0)},
        "eval": {"version": es["current"]["version"], "questions": es["current"]["questions"], "prod_alias": pa,
                 "prod_ran": bool(prod_v and not prod_v["stale"]), "correct": (prod_v or {}).get("correct"),
                 "of": (prod_v or {}).get("questions"), "prod_version": (prod_v or {}).get("dataset_version")},
        "judged": {"n": len(judged), "of": len(rows), "ok": sum(1 for r in judged if r["RF"] >= thr), "judges": len(trust)},
        "suggestions": {"pending": sugg},
        "improve": improve_counts(a),
        "review": {"candidates": len(review_candidates(a)),
                   **q1(f"""SELECT COUNT_IF(STATUS IN ('suggested', 'failed')) AS "drafts", COUNT_IF(STATUS = 'approved') AS "approved"
                            FROM {FW}.SUGGESTED_QUESTIONS WHERE AGENT_ID = %s""", (a,))},
        "trust": {"judges": trust, "gate": jm["gate"]},
    }


# ------------------------------------------------------------------ review queues
@router.get("/api/review")
def review(agent: str = None):
    a = A(agent)
    proposals = qs(f"SELECT * FROM {FW}.PROPOSED_CONCEPTS WHERE AGENT_ID = %s ORDER BY STATUS = 'proposed' DESC, "
                   f"FAILURE_LIFT DESC NULLS LAST, MEMBER_COUNT DESC", (a,))
    escalations = qs(f"SELECT * FROM {FW}.QUEUE WHERE AGENT_ID = %s ORDER BY 1 DESC LIMIT 200", (a,))
    # Calibration: traces with an informed-judge score but no human label yet, plus existing labels.
    to_label = qs(f"""SELECT REQUEST_ID, METRIC, JUDGE_VERSION_ID, JUDGE_SCORE AS SCORE, REASON, LEFT(QUESTION, 400) AS QUESTION,
                             LEFT(ANSWER, 1500) AS ANSWER, ALIAS, PRIORITY_GROUP
                      FROM {FW}.V_LABEL_QUEUE WHERE AGENT_ID = %s LIMIT 25""", (a,))
    cal = qs(f"SELECT * FROM {FW}.CAL_RESULTS WHERE AGENT_ID = %s ORDER BY CALIBRATED_AT DESC LIMIT 50", (a,))
    judges = qs(f"SELECT * FROM {FW}.JUDGE_VERSIONS WHERE AGENT_ID = %s ORDER BY 1", (a,))
    return {"proposals": proposals, "escalations": escalations, "to_label": to_label, "judges": judges, "calibration": cal}


@router.get("/api/review/proposal/{proposal_id}")
def proposal_detail(proposal_id: str, agent: str = None):
    """One mined concept proposal with its evidence: the questions behind it, the phrases that clustered, the failure
    lift against the baseline, the AI's assessment, and the existing concepts it could merge into."""
    a = A(agent)
    p = q1(f"SELECT * FROM {FW}.PROPOSED_CONCEPTS WHERE AGENT_ID = %s AND PROPOSAL_ID = %s", (a, proposal_id))
    if not p:
        raise HTTPException(404, "unknown proposal")
    for k in ("SYNONYMS", "EXAMPLE_TRACES", "POOL_REASONS", "LIFT_DETAIL", "JUDGE_VERDICT"):
        p[k] = jv(p.get(k))
    ids = [str(x) for x in (p["EXAMPLE_TRACES"] or [])][:20]
    questions = qs(f"""SELECT REQUEST_ID, LEFT(QUESTION, 400) AS QUESTION, START_TS, ALIAS, SOURCE FROM {FW}.V_TRACES
                       WHERE AGENT_ID = %s AND ARRAY_CONTAINS(REQUEST_ID::VARIANT, PARSE_JSON(%s)) ORDER BY START_TS DESC""",
                   (a, json.dumps(ids))) if ids else []
    spans = qs(f"""SELECT c.EVIDENCE_SPAN AS SPAN, COUNT(*) AS N FROM {FW}.DISCOVERY_CLUSTERS k
                   JOIN {FW}.INTENT_CANDIDATES c ON c.AGENT_ID = k.AGENT_ID AND c.SOURCE = k.SOURCE
                        AND c.SOURCE_ID = k.SOURCE_ID AND c.CANDIDATE_ID = k.CANDIDATE_ID
                   WHERE k.AGENT_ID = %s AND k.CLUSTER_ID = %s AND c.EVIDENCE_SPAN IS NOT NULL
                   GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 25""", (a, p["CLUSTER_ID"]))
    # every layer is a valid merge target: "Bookings Variance" mislabelled capability should still merge into a business concept
    concepts = qs(f"""SELECT CONCEPT_ID, NAME, LAYER FROM {FW}.CONCEPTS WHERE AGENT_ID = %s AND LAYER IN ('business', 'capability')
                      AND STATUS NOT IN ('retired', 'rejected', 'proposed')
                      ORDER BY IFF(LAYER = COALESCE(%s, 'business'), 0, 1), LAYER, NAME""", (a, p.get("LAYER")))
    nearest = ((p["LIFT_DETAIL"] or {}).get("nearest_concept") or "").lower()
    return {"proposal": p, "questions": questions, "spans": spans, "concepts": concepts,
            "nearest": next((c for c in concepts if c["CONCEPT_ID"].lower() == nearest), None)}


@router.post("/api/review/proposal/{proposal_id}")
def review_proposal(proposal_id: str, d: Decision, agent: str = None):
    if d.decision not in ("approved", "rejected", "merged"):
        raise HTTPException(400, "decision must be approved | rejected | merged")
    a = A(agent)
    verb = {"approved": "approve", "rejected": "reject", "merged": "merge"}[d.decision]
    p = d.payload or {}
    r = call_if_exists("ONTOLOGY", ["REVIEW_PROPOSAL"], a, proposal_id, verb, p.get("name"), p.get("description"),
                       p.get("merge_into"), d.comment)
    if r is not None:  # proc writes its own REVIEWS row
        return {"ok": True, "result": r}
    review_log(a, "proposal", proposal_id, d)
    q(f"UPDATE {FW}.PROPOSED_CONCEPTS SET STATUS = %s WHERE AGENT_ID = %s AND PROPOSAL_ID = %s",
      (d.decision, a, proposal_id))
    return {"ok": True}


@router.post("/api/review/escalation/{queue_id}")
def review_escalation(queue_id: str, d: Decision, agent: str = None):
    if d.decision not in ("approved", "rejected"):
        raise HTTPException(400, "decision must be approved | rejected")
    a = A(agent)
    review_log(a, "escalation", queue_id, d)
    if d.decision == "approved":
        r = call_if_exists("ESCALATE", ["APPROVE_ESCALATION", "APPROVE"], a, queue_id)
        if r is not None:
            return {"ok": True, "result": r}
    cols = {c["COLUMN_NAME"] for c in qs(f"SELECT COLUMN_NAME FROM {DB}.INFORMATION_SCHEMA.COLUMNS "
                                          f"WHERE TABLE_SCHEMA = %s AND TABLE_NAME = 'QUEUE'", (SCHEMA,))}
    pk = "QUEUE_ID" if "QUEUE_ID" in cols else "ESCALATION_ID"
    q(f"UPDATE {FW}.QUEUE SET STATUS = %s WHERE AGENT_ID = %s AND {pk} = %s", (d.decision, a, queue_id))
    return {"ok": True}


@router.post("/api/review/calibrate")
def calibrate(agent: str = None, metric: str = None):
    a = A(agent)
    r = call_if_exists("JUDGE", ["CALIBRATE"], a, metric, False)
    if r is None:
        raise HTTPException(409, f"{FW}.CALIBRATE is not deployed yet")
    if isinstance(r, list) and r:
        r = jv(list(r[0].values())[0])
    return {"result": r}


def register(app):
    router.register(app)
