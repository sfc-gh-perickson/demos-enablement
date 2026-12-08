"""Personas (who asks what), the persona x question-type matrix and cell suggestions."""
import json
import re

from fastapi import HTTPException
from pydantic import BaseModel

from common import Routes, A, FW, background, jv, q, qs
from routes.evalset import alias_sql, current_eval_qids, eval_set_status, pass_threshold, prod_alias, scope_aliases

router = Routes()


# ------------------------------------------------------------------ personas (step 1 of the story: who asks what)
# Persona per trace: TRACE_PERSONA (SIM > USER_MAP > INFERRED). Question type per trace: its intent_type concept
# (CONCEPT_MAP). Eval-set questions: QUESTION_TAGS. Judged correct: reference-free answer_correctness_rf.
PERSONA_FIELDS = ["NAME", "DESCRIPTION", "GOALS", "VOCABULARY", "WEIGHT", "SUCCESS_SIGNAL", "DATA_LITERACY", "STAKES", "DATA_SCOPE"]


def prod_question_rows(a, versions="prod"):
    """One row per production trace: persona (+ how we know), question type(s), topic, reference-free correctness."""
    tf, tfp = alias_sql("t.ALIAS", scope_aliases(a, versions))
    return qs(f"""SELECT t.REQUEST_ID, LEFT(t.QUESTION, 300) AS QUESTION, t.START_TS, t.ALIAS, p.PERSONA_ID, p.METHOD, p.TOPIC_ID,
                         ARRAY_UNIQUE_AGG(IFF(k.LAYER = 'intent_type', m.CONCEPT_ID, NULL)) AS TYPES,
                         ANY_VALUE(j.SCORES:answer_correctness_rf::FLOAT) AS RF
                  FROM {FW}.V_TRACES t
                  LEFT JOIN {FW}.TRACE_PERSONA p ON p.AGENT_ID = t.AGENT_ID AND p.REQUEST_ID = t.REQUEST_ID
                  LEFT JOIN {FW}.CONCEPT_MAP m ON m.AGENT_ID = t.AGENT_ID AND m.SOURCE = 'TRACE' AND m.SOURCE_ID = t.REQUEST_ID
                  LEFT JOIN {FW}.CONCEPTS k ON k.AGENT_ID = m.AGENT_ID AND k.CONCEPT_ID = m.CONCEPT_ID
                  LEFT JOIN {FW}.TRACE_JUDGE j ON j.AGENT_ID = t.AGENT_ID AND j.REQUEST_ID = t.REQUEST_ID
                  WHERE t.AGENT_ID = %s AND t.SOURCE = 'PROD' AND t.QUESTION IS NOT NULL{tf}
                  GROUP BY 1, 2, 3, 4, 5, 6, 7""", (a, *tfp))


@router.get("/api/personas")
def personas(agent: str = None):
    a = A(agent)
    ps = qs(f"SELECT * FROM {FW}.PERSONAS WHERE AGENT_ID = %s AND STATUS <> 'rejected' ORDER BY WEIGHT DESC NULLS LAST, NAME", (a,))
    rows = prod_question_rows(a)
    _, cur = current_eval_qids(a)
    tags = [t for t in qs(f"SELECT * FROM {FW}.QUESTION_TAGS WHERE AGENT_ID = %s", (a,)) if t["QUESTION_ID"] in cur]
    for x in ps:
        for k in ("GOALS", "VOCABULARY", "EXAMPLE_QUESTIONS"):
            x[k] = jv(x.get(k)) or []
        mine = [r for r in rows if r["PERSONA_ID"] == x["PERSONA_ID"]]
        x["PROD_QUESTIONS"] = len(mine)
        x["PROD_KNOWN"] = sum(1 for r in mine if r["METHOD"] in ("SIM", "USER_MAP"))
        x["EVAL_QUESTIONS"] = sum(1 for t in tags if t["PERSONA_ID"] == x["PERSONA_ID"])
    return {"personas": ps, "prod_total": len(rows), "unattributed": sum(1 for r in rows if not r["PERSONA_ID"]),
            "eval_total": len(tags),
            "user_map": qs(f"SELECT USER_NAME, PERSONA_ID FROM {FW}.USER_PERSONAS WHERE AGENT_ID = %s ORDER BY USER_NAME", (a,)),
            "users": qs(f"""SELECT USER_NAME, COUNT(*) AS N FROM {FW}.V_TRACES WHERE AGENT_ID = %s AND SOURCE = 'PROD' AND USER_NAME IS NOT NULL
                            GROUP BY 1 ORDER BY 2 DESC LIMIT 50""", (a,)),
            "rules": qs(f"SELECT RULE_ID, NAME, RULE_TEXT, STATUS FROM {FW}.BUSINESS_RULES WHERE AGENT_ID = %s AND STATUS <> 'rejected' ORDER BY NAME", (a,)),
            "out_of_scope": qs(f"SELECT OOS_ID, NAME, DESCRIPTION, EXPECTED_BEHAVIOR, STATUS FROM {FW}.OUT_OF_SCOPE WHERE AGENT_ID = %s AND STATUS <> 'rejected' ORDER BY NAME", (a,)),
            "types": matrix_cols(a, "type")}


class PersonaIn(BaseModel):
    persona_id: str | None = None
    name: str
    description: str | None = None
    goals: list[str] = []
    vocabulary: list[str] = []
    example_questions: list[str] = []
    weight: float = 1
    success_signal: str | None = None
    data_literacy: str | None = None
    stakes: str | None = None
    data_scope: str | None = None


@router.post("/api/personas")
def persona_save(b: PersonaIn, agent: str = None):
    """Create or edit a persona card; a human edit marks it confirmed."""
    a = A(agent)
    pid = b.persona_id or "persona." + re.sub(r"[^a-z0-9]+", "_", b.name.lower()).strip("_")[:40]
    vals = [b.name, b.description, json.dumps(b.goals), json.dumps(b.vocabulary), json.dumps([s for s in b.example_questions if s.strip()][:8]), b.weight, b.success_signal, b.data_literacy, b.stakes, b.data_scope]
    q(f"""MERGE INTO {FW}.PERSONAS t USING (SELECT %s AS A, %s AS P) s ON t.AGENT_ID = s.A AND t.PERSONA_ID = s.P
          WHEN MATCHED THEN UPDATE SET NAME = %s, DESCRIPTION = %s, GOALS = PARSE_JSON(%s), VOCABULARY = PARSE_JSON(%s), EXAMPLE_QUESTIONS = PARSE_JSON(%s), WEIGHT = %s,
               SUCCESS_SIGNAL = %s, DATA_LITERACY = %s, STAKES = %s, DATA_SCOPE = %s, STATUS = 'confirmed', UPDATED_AT = CURRENT_TIMESTAMP()
          WHEN NOT MATCHED THEN INSERT (AGENT_ID, PERSONA_ID, NAME, DESCRIPTION, GOALS, VOCABULARY, EXAMPLE_QUESTIONS, WEIGHT, SUCCESS_SIGNAL, DATA_LITERACY,
               STAKES, DATA_SCOPE, STATUS)
               VALUES (s.A, s.P, %s, %s, PARSE_JSON(%s), PARSE_JSON(%s), PARSE_JSON(%s), %s, %s, %s, %s, %s, 'confirmed')""", (a, pid, *vals, *vals))
    return {"persona_id": pid}


class UserMap(BaseModel):
    user_name: str
    persona_id: str | None = None   # None = remove the mapping


@router.post("/api/personas/user-map")
def persona_user_map(b: UserMap, agent: str = None):
    """Map a Snowflake user to a persona (authoritative over inference), then re-attribute that user's traces."""
    a = A(agent)
    if b.persona_id:
        q(f"""MERGE INTO {FW}.USER_PERSONAS t USING (SELECT %s AS A, %s AS U) s ON t.AGENT_ID = s.A AND t.USER_NAME = s.U
              WHEN MATCHED THEN UPDATE SET PERSONA_ID = %s, UPDATED_AT = CURRENT_TIMESTAMP()
              WHEN NOT MATCHED THEN INSERT (AGENT_ID, USER_NAME, PERSONA_ID) VALUES (s.A, s.U, %s)""", (a, b.user_name, b.persona_id, b.persona_id))
    else:
        q(f"DELETE FROM {FW}.USER_PERSONAS WHERE AGENT_ID = %s AND USER_NAME = %s", (a, b.user_name))
        q(f"""DELETE FROM {FW}.TRACE_PERSONA p USING {FW}.V_TRACES t WHERE p.AGENT_ID = %s AND p.METHOD = 'USER_MAP'
              AND t.AGENT_ID = p.AGENT_ID AND t.REQUEST_ID = p.REQUEST_ID AND UPPER(t.USER_NAME) = UPPER(%s)""", (a, b.user_name))
    q(f"CALL {FW}.ATTRIBUTE_PERSONAS(%s, 200)", (a,))
    return {"ok": True}


def matrix_cols(a, axis):
    if axis == "topic":
        return [{"id": r["TOPIC_ID"], "name": r["NAME"]} for r in qs(
            f"SELECT TOPIC_ID, NAME FROM {FW}.TAXONOMY WHERE AGENT_ID = %s AND STATUS <> 'rejected' ORDER BY NAME", (a,))]
    return [{"id": r["CONCEPT_ID"], "name": r["NAME"]} for r in qs(
        f"SELECT CONCEPT_ID, NAME FROM {FW}.CONCEPTS WHERE AGENT_ID = %s AND LAYER = 'intent_type' AND STATUS NOT IN ('retired', 'rejected') ORDER BY NAME", (a,))]


def cell_cols(r, axis):
    return [r["TOPIC_ID"]] if axis == "topic" else (jv(r["TYPES"]) or [])


@router.get("/api/personas/matrix")
def persona_matrix(agent: str = None, axis: str = "type", versions: str = "prod"):
    """Persona x question type (or topic): production questions, eval-set questions, judged correct on production."""
    a = A(agent)
    axis = "topic" if axis == "topic" else "type"
    thr = pass_threshold(a)
    rows = prod_question_rows(a, versions)
    v, cur = current_eval_qids(a)
    tags = [t for t in qs(f"SELECT * FROM {FW}.QUESTION_TAGS WHERE AGENT_ID = %s", (a,)) if t["QUESTION_ID"] in cur]
    cells = {}
    def cell(pid, cid):
        return cells.setdefault(f"{pid}|{cid}", {"persona": pid, "col": cid, "prod": 0, "known": 0, "eval": 0, "judged": 0, "judged_ok": 0})
    for r in rows:
        for cid in cell_cols(r, axis):
            if not cid:
                continue
            c = cell(r["PERSONA_ID"] or "unknown", cid)
            c["prod"] += 1
            c["known"] += r["METHOD"] in ("SIM", "USER_MAP")
            if r["RF"] is not None:
                c["judged"] += 1
                c["judged_ok"] += r["RF"] >= thr
    for t in tags:
        cid = t["TOPIC_ID"] if axis == "topic" else t["QUESTION_TYPE"]
        if cid:
            cell(t["PERSONA_ID"] or "unknown", cid)["eval"] += 1
    ps = [{"id": x["PERSONA_ID"], "name": x["NAME"]} for x in qs(
        f"SELECT PERSONA_ID, NAME FROM {FW}.PERSONAS WHERE AGENT_ID = %s AND STATUS <> 'rejected' ORDER BY WEIGHT DESC NULLS LAST, NAME", (a,))]
    if any(c["persona"] == "unknown" for c in cells.values()):
        ps.append({"id": "unknown", "name": "Unknown"})
    cols = matrix_cols(a, axis)
    gaps = sum(1 for c in cells.values() if c["prod"] and not c["eval"])
    return {"axis": axis, "rows": ps, "cols": cols, "cells": list(cells.values()), "eval_version": v, "gaps": gaps,
            "pass_threshold": thr, "prod_alias": prod_alias(a)}


@router.get("/api/personas/cell")
def persona_cell(persona: str, col: str, agent: str = None, axis: str = "type", versions: str = "prod"):
    a = A(agent)
    axis = "topic" if axis == "topic" else "type"
    thr = pass_threshold(a)
    prod = [r for r in prod_question_rows(a, versions) if (r["PERSONA_ID"] or "unknown") == persona and col in cell_cols(r, axis)]
    v, cur = current_eval_qids(a)
    key = "TOPIC_ID" if axis == "topic" else "QUESTION_TYPE"
    tags = [t for t in qs(f"SELECT * FROM {FW}.QUESTION_TAGS WHERE AGENT_ID = %s AND {key} = %s", (a, col))
            if t["QUESTION_ID"] in cur and (t["PERSONA_ID"] or "unknown") == persona]
    es = eval_set_status(a, scope_aliases(a, "prod"))
    qtext = {r["QUESTION_ID"]: r["Q"] for r in qs(f"""SELECT QUESTION_ID, ANY_VALUE(INPUT_QUERY) AS Q FROM {FW}.DATASET_ROWS
                                                     WHERE AGENT_ID = %s AND DATASET_VERSION = %s GROUP BY 1""", (a, v))} if v else {}
    pa = prod_alias(a)
    def prod_result(qid):
        sc = (es["question_results"].get(qid) or {}).get(pa)
        return None if sc is None else {"score": sc, "correct": float(sc) >= thr}
    evals = [{"QUESTION_ID": t["QUESTION_ID"], "QUESTION": qtext.get(t["QUESTION_ID"]), "PROD": prod_result(t["QUESTION_ID"])} for t in tags]
    concepts = qs(f"""SELECT k.CONCEPT_ID, k.NAME, COUNT(DISTINCT m.SOURCE_ID) AS N FROM {FW}.CONCEPT_MAP m
                      JOIN {FW}.CONCEPTS k ON k.AGENT_ID = m.AGENT_ID AND k.CONCEPT_ID = m.CONCEPT_ID AND k.LAYER = 'business'
                      WHERE m.AGENT_ID = %s AND m.SOURCE = 'TRACE' AND m.SOURCE_ID IN (SELECT VALUE::STRING FROM TABLE(FLATTEN(PARSE_JSON(%s))))
                      GROUP BY 1, 2 ORDER BY 3 DESC LIMIT 8""", (a, json.dumps([r["REQUEST_ID"] for r in prod])))
    return {"prod": [{**r, "OK": None if r["RF"] is None else r["RF"] >= thr} for r in prod], "evals": evals, "concepts": concepts,
            "eval_version": v, "prod_alias": pa, "correct_threshold": thr}


class CellSuggest(BaseModel):
    persona: str
    concept_id: str | None = None   # a business concept of the cell; None = the cell's most asked one


@router.post("/api/personas/suggest")
def persona_suggest(b: CellSuggest, agent: str = None):
    """Draft an eval question for a persona, from that persona's production questions about the concept."""
    a = A(agent)
    if not b.concept_id:
        raise HTTPException(400, "pick a business concept from the cell")
    pid = None if b.persona == "unknown" else b.persona
    return background("suggest", lambda j: q(f"CALL {FW}.SUGGEST_QUESTIONS(%s, %s, %s, %s)", (a, 1, b.concept_id, pid)),
                      agent_id=a, concept_id=b.concept_id, persona=pid)


def register(app):
    router.register(app)
