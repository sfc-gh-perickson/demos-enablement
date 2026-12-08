"""Ontology views: concept / asset 360, the ontology map and relations, the pipeline walk-through and the heatmap."""
import json

from fastapi import HTTPException

from common import Routes, A, FW, jv, q1, qs
from routes.evalset import (
    BUILTIN_LABELS, JUDGE_ORDER, SOURCES, alias_scores, alias_sql, aliases_in_order, concept_assets,
    concept_health, current_eval_qids, eval_set_status, judge_labels, judge_metrics, pass_threshold, prod_alias,
    scope_aliases, scoped_coverage)

router = Routes()


def asset_health(x):
    return x.get("AC") if x.get("AC") is not None else x.get("RF")


@router.get("/api/concepts/{concept_id}/360")
def concept_360(concept_id: str, agent: str = None, versions: str = "prod"):
    a = A(agent)
    palias = prod_alias(a)
    aliases = scope_aliases(a, versions)
    if concept_id.startswith("proposed:"):
        p = q1(f"SELECT * FROM {FW}.PROPOSED_CONCEPTS WHERE AGENT_ID = %s AND PROPOSAL_ID = %s",
               (a, concept_id.split(":", 1)[1]))
        ex = p.get("EXAMPLE_TRACES") or []
        rids = [e.get("request_id") if isinstance(e, dict) else e for e in ex][:20]
        traces = qs(f"SELECT REQUEST_ID, START_TS, ALIAS, QUESTION FROM {FW}.V_TRACES WHERE AGENT_ID = %s "
                    f"AND ARRAY_CONTAINS(REQUEST_ID::VARIANT, PARSE_JSON(%s))", (a, json.dumps(rids))) if rids else []
        return {"concept": {"CONCEPT_ID": concept_id, "NAME": p.get("NAME"), "LAYER": p.get("LAYER"), "STATUS": "proposed",
                            "DESCRIPTION": p.get("DESCRIPTION"), "SYNONYMS": p.get("SYNONYMS"), "ORIGIN": "MINED",
                            "FAILURE_LIFT": p.get("FAILURE_LIFT"), "LIFT_DETAIL": p.get("LIFT_DETAIL"),
                            "JUDGE_VERDICT": p.get("JUDGE_VERDICT"), "PROPOSAL_ID": p.get("PROPOSAL_ID")},
                "related": [], "traces": traces, "evals": [], "by_alias": [], "suggestions": [], "prod_alias": palias}
    c = q1(f"SELECT * FROM {FW}.CONCEPTS WHERE AGENT_ID = %s AND CONCEPT_ID = %s", (a, concept_id))
    cov = scoped_coverage(a, aliases).get(concept_id) or {}
    related = qs(f"""SELECT l.REL, IFF(l.SRC_CONCEPT = %(c)s, 'out', 'in') AS DIR,
                            IFF(l.SRC_CONCEPT = %(c)s, l.DST_CONCEPT, l.SRC_CONCEPT) AS OTHER_ID, o.NAME AS OTHER_NAME, o.LAYER AS OTHER_LAYER,
                            l.NOTE
                     FROM {FW}.CONCEPT_LINKS l
                     JOIN {FW}.CONCEPTS o ON o.AGENT_ID = l.AGENT_ID
                      AND o.CONCEPT_ID = IFF(l.SRC_CONCEPT = %(c)s, l.DST_CONCEPT, l.SRC_CONCEPT)
                     WHERE l.AGENT_ID = %(a)s AND (l.SRC_CONCEPT = %(c)s OR l.DST_CONCEPT = %(c)s)
                     ORDER BY l.REL, o.NAME""", {"a": a, "c": concept_id})
    cooc = qs(f"""WITH m AS (SELECT DISTINCT SOURCE_ID, CONCEPT_ID FROM {FW}.CONCEPT_MAP WHERE AGENT_ID = %(a)s AND SOURCE = 'TRACE')
                  SELECT y.CONCEPT_ID AS OTHER_ID, o.NAME AS OTHER_NAME, o.LAYER AS OTHER_LAYER, COUNT(*) AS N
                  FROM m x JOIN m y ON x.SOURCE_ID = y.SOURCE_ID AND y.CONCEPT_ID <> x.CONCEPT_ID
                  JOIN {FW}.CONCEPTS o ON o.AGENT_ID = %(a)s AND o.CONCEPT_ID = y.CONCEPT_ID
                  WHERE x.CONCEPT_ID = %(c)s GROUP BY 1, 2, 3 ORDER BY 4 DESC LIMIT 12""", {"a": a, "c": concept_id})
    traces = qs(f"""SELECT tc.REQUEST_ID, ANY_VALUE(tc.START_TS) AS START_TS, ANY_VALUE(tc.ALIAS) AS ALIAS,
                           BOOLOR_AGG(tc.IS_PRIMARY) AS IS_PRIMARY, MAX(tc.CONFIDENCE) AS CONFIDENCE,
                           ANY_VALUE(tc.RF_MEAN) AS RF_MEAN, ANY_VALUE(tc.RF_MIN) AS RF_MIN, ANY_VALUE(tc.SCORES) AS SCORES,
                           ANY_VALUE(tc.FEEDBACK_POSITIVE) AS FEEDBACK_POSITIVE, BOOLOR_AGG(tc.IS_REPHRASED) AS IS_REPHRASED,
                           ANY_VALUE(t.QUESTION) AS QUESTION, LEFT(ANY_VALUE(t.ANSWER), 600) AS ANSWER
                    FROM {FW}.TRACE_CONCEPT tc
                    JOIN {FW}.V_TRACES t ON t.AGENT_ID = tc.AGENT_ID AND t.REQUEST_ID = tc.REQUEST_ID
                    WHERE tc.AGENT_ID = %s AND tc.CONCEPT_ID = %s AND tc.SOURCE = 'PROD'{alias_sql("tc.ALIAS", aliases)[0]}
                    GROUP BY 1 ORDER BY START_TS DESC LIMIT 40""", (a, concept_id, *alias_sql("tc.ALIAS", aliases)[1]))
    if traces:  # the other concepts each trace touches (a trace maps to several concepts)
        others = qs(f"""SELECT m.SOURCE_ID, ARRAY_AGG(DISTINCT OBJECT_CONSTRUCT('id', m.CONCEPT_ID, 'name', o.NAME, 'layer', o.LAYER)) AS C
                        FROM {FW}.CONCEPT_MAP m JOIN {FW}.CONCEPTS o ON o.AGENT_ID = m.AGENT_ID AND o.CONCEPT_ID = m.CONCEPT_ID
                        WHERE m.AGENT_ID = %s AND m.SOURCE = 'TRACE' AND m.CONCEPT_ID <> %s
                          AND ARRAY_CONTAINS(m.SOURCE_ID::VARIANT, PARSE_JSON(%s)) GROUP BY 1""",
                    (a, concept_id, json.dumps([t["REQUEST_ID"] for t in traces])))
        om = {o["SOURCE_ID"]: o["C"] for o in others}
        used = qs(f"""SELECT REQUEST_ID, ARRAY_AGG(OBJECT_CONSTRUCT('id', ASSET_ID, 'type', ASSET_TYPE, 'kind', ASSET_KIND,
                                                              'name', ASSET_NAME)) AS U
                      FROM {FW}.TRACE_ASSETS WHERE AGENT_ID = %s AND ASSET_TYPE NOT IN ('TOOL')
                        AND ARRAY_CONTAINS(REQUEST_ID::VARIANT, PARSE_JSON(%s)) GROUP BY 1""",
                  (a, json.dumps([t["REQUEST_ID"] for t in traces])))
        um = {u["REQUEST_ID"]: u["U"] for u in used}
        for t in traces:
            t["OTHER_CONCEPTS"] = om.get(t["REQUEST_ID"], [])
            t["ASSETS"] = um.get(t["REQUEST_ID"], [])
    # eval rows mapped to this concept, with answer_correctness per alias (latest run per alias)
    evals = qs(f"""WITH rows_ AS (
                     SELECT DISTINCT m.SOURCE_ID AS ROW_ID FROM {FW}.CONCEPT_MAP m
                     WHERE m.AGENT_ID = %(a)s AND m.SOURCE = 'EVAL_ROW' AND m.CONCEPT_ID = %(c)s
                     UNION
                     SELECT r.ROW_ID FROM {FW}.DATASET_ROWS r JOIN {FW}.QUESTIONS q
                       ON q.AGENT_ID = r.AGENT_ID AND q.QUESTION_ID = r.QUESTION_ID
                     WHERE r.AGENT_ID = %(a)s AND ARRAY_CONTAINS(%(c)s::VARIANT, q.CONCEPT_HINTS)),
                   latest AS (SELECT ROW_ID, ANY_VALUE(QUESTION_ID) AS QUESTION_ID, ANY_VALUE(INPUT_QUERY) AS INPUT_QUERY,
                                     MAX_BY(GROUND_TRUTH, DATASET_VERSION) AS GROUND_TRUTH, MIN(DATASET_VERSION) AS SINCE_VERSION
                              FROM {FW}.DATASET_ROWS WHERE AGENT_ID = %(a)s GROUP BY 1),
                   sc AS (SELECT rr.ROW_ID, ru.ALIAS, MAX_BY(s.SCORE, ru.STARTED_AT) AS AC, MAX_BY(ru.RUN_NAME, ru.STARTED_AT) AS RUN_NAME
                          FROM {FW}.RUN_RESULTS rr
                          JOIN {FW}.RUNS ru ON ru.AGENT_ID = rr.AGENT_ID AND ru.RUN_NAME = rr.RUN_NAME
                          JOIN {FW}.RUN_SCORES s ON s.AGENT_ID = rr.AGENT_ID AND s.RUN_NAME = rr.RUN_NAME
                           AND s.REQUEST_ID = rr.REQUEST_ID AND s.METRIC = 'answer_correctness'
                          WHERE rr.AGENT_ID = %(a)s AND ru.ALIAS IS NOT NULL GROUP BY 1, 2)
                   SELECT l.ROW_ID, l.QUESTION_ID, l.INPUT_QUERY, l.GROUND_TRUTH:ground_truth_output::STRING AS GROUND_TRUTH,
                          l.SINCE_VERSION, q.ORIGIN,
                          OBJECT_AGG(sc.ALIAS, sc.AC::VARIANT) AS BY_ALIAS
                   FROM rows_ JOIN latest l USING (ROW_ID)
                   LEFT JOIN {FW}.QUESTIONS q ON q.AGENT_ID = %(a)s AND q.QUESTION_ID = l.QUESTION_ID
                   LEFT JOIN sc ON sc.ROW_ID = l.ROW_ID
                   GROUP BY 1, 2, 3, 4, 5, 6 ORDER BY 1""", {"a": a, "c": concept_id})
    sc = alias_scores(a).get(concept_id, {})
    by_alias = [{"ALIAS": al, "AC": sc[al]["ac"], "N": sc[al]["n"]} for al in aliases_in_order(a, {concept_id: sc})]
    sugg = qs(f"SELECT * FROM {FW}.SUGGESTED_QUESTIONS WHERE AGENT_ID = %s AND CONCEPT_ID = %s ORDER BY CREATED_AT DESC",
              (a, concept_id))

    # where the concept link comes from: asked in the question vs governed definition used to answer
    # headline: the same number the "fails most evals" flag uses -- eval questions written for the concept, on prod
    es = eval_set_status(a, aliases)
    ec = es["concepts"].get(concept_id) or {"questions": 0, "by_alias": {}}
    pq = ec["by_alias"].get(palias) or {}
    prod_written = {"passed": pq.get("correct", 0), "scored": pq.get("questions", 0)}
    eval_questions = {"questions": ec["questions"], "current": es["current"],
                      "by_alias": [{"alias": v["alias"], "dataset_version": v["dataset_version"], "stale": v["stale"],
                                    **(ec["by_alias"].get(v["alias"]) or {"correct": 0, "questions": 0})} for v in es["versions"]],
                      "not_run": es["not_run"]}
    # per-question results come only from complete runs of the eval set; list only questions of the current version
    cur_rows = {r["QUESTION_ID"] for r in qs(f"SELECT QUESTION_ID FROM {FW}.DATASET_ROWS WHERE AGENT_ID = %s AND DATASET_VERSION = %s",
                                             (a, es["current"]["version"]))} if es["current"]["version"] else set()
    evals = [{**e, "BY_ALIAS": es["question_results"].get(e["QUESTION_ID"], {})} for e in evals if e["QUESTION_ID"] in cur_rows]
    tf, tfp = alias_sql("b.ALIAS", aliases)
    thr = pass_threshold(a)
    # production questions per source, with the reference-free correctness judge (no expected answer needed)
    src_rows = qs(f"""SELECT SRC, COUNT(*) AS N, COUNT(RF_AC) AS JUDGED, COUNT_IF(RF_AC >= %s) AS JUDGED_OK FROM (
                        SELECT s.REQUEST_ID, LISTAGG(s.SOURCE, '+') WITHIN GROUP (ORDER BY s.SOURCE) AS SRC,
                               ANY_VALUE(j.SCORES:answer_correctness_rf::FLOAT) AS RF_AC
                        FROM {FW}.V_TRACE_CONCEPT_SOURCE s
                        JOIN {FW}.TRACE_BASE b ON b.AGENT_ID = s.AGENT_ID AND b.REQUEST_ID = s.REQUEST_ID AND b.SOURCE = 'PROD'
                        LEFT JOIN {FW}.TRACE_JUDGE j ON j.AGENT_ID = s.AGENT_ID AND j.REQUEST_ID = s.REQUEST_ID
                        WHERE s.AGENT_ID = %s AND s.CONCEPT_ID = %s{tf} GROUP BY 1) GROUP BY 1""", (thr, a, concept_id, *tfp))
    traces_by_source = {"asked_only": 0, "used_only": 0, "both": 0}
    judged_by_source = {k: {"passed": 0, "scored": 0} for k in ("asked", "used", "both")}
    for r in src_rows:
        k = {"ASKED": "asked_only", "USED": "used_only"}.get(r["SRC"], "both")
        traces_by_source[k] += r["N"]
        for src in {"asked_only": ["asked"], "used_only": ["used"], "both": ["asked", "used", "both"]}[k]:
            judged_by_source[src]["passed"] += r["JUDGED_OK"]
            judged_by_source[src]["scored"] += r["JUDGED"]
    governed = qs(f"""SELECT ac.ASSET_ID, ac.METHOD, ANY_VALUE(ta.ASSET_TYPE) AS ASSET_TYPE, ANY_VALUE(ta.ASSET_NAME) AS ASSET_NAME
                      FROM {FW}.ASSET_CONCEPT ac
                      LEFT JOIN {FW}.TRACE_ASSETS ta ON ta.AGENT_ID = ac.AGENT_ID AND ta.ASSET_ID = ac.ASSET_ID
                      WHERE ac.AGENT_ID = %s AND ac.CONCEPT_ID = %s GROUP BY 1, 2 ORDER BY 3, 4""", (a, concept_id))
    if aliases:
        by_alias = [x for x in by_alias if x["ALIAS"] in aliases]
        for e in evals:
            e["BY_ALIAS"] = {k: v for k, v in (e.get("BY_ALIAS") or {}).items() if k in aliases}
    # what actually answered this concept: assets in its traces (prod + eval runs) for the scoped versions
    practice = sorted(concept_assets(a, aliases, concept_id), key=lambda x: (-x["N"], x["ASSET_NAME"] or ""))
    for x in practice:
        x["HEALTH"] = asset_health(x)
    # declared binding (from bootstrap) vs the members actually used, so drift between the two is visible
    b = c.get("BINDING") if isinstance(c.get("BINDING"), dict) else {}
    declared = f"m:{(b.get('sv') or '').upper()}:{(b.get('member') or '').upper()}" if b.get("sv") and b.get("member") else None
    h, src = concept_health(cov, sc, palias)
    return {"concept": {**c, "HEALTH": h, "HEALTH_SOURCE": src}, "coverage": cov, "related": related, "cooccurs": cooc,
            "traces": traces, "evals": evals, "by_alias": by_alias, "suggestions": sugg, "prod_alias": palias,
            "answered_in_practice": practice, "declared_member": declared,
            "declared_used": any(x["ASSET_ID"] == declared for x in practice) if declared else None,
            "versions": "all" if not aliases else "prod", "pass_threshold": pass_threshold(a),
            "traces_by_source": traces_by_source, "governed_definitions": governed,
            "prod_written": prod_written, "eval_questions": eval_questions, "judged_by_source": judged_by_source,
            "who_asks": qs(f"""SELECT COALESCE(p.PERSONA_ID, 'unknown') AS PERSONA_ID, ANY_VALUE(pp.NAME) AS NAME, COUNT(DISTINCT tc.REQUEST_ID) AS N,
                                     COUNT(DISTINCT IFF(p.METHOD IN ('SIM', 'USER_MAP'), tc.REQUEST_ID, NULL)) AS KNOWN
                              FROM {FW}.TRACE_CONCEPT tc
                              LEFT JOIN {FW}.TRACE_PERSONA p ON p.AGENT_ID = tc.AGENT_ID AND p.REQUEST_ID = tc.REQUEST_ID
                              LEFT JOIN {FW}.PERSONAS pp ON pp.AGENT_ID = p.AGENT_ID AND pp.PERSONA_ID = p.PERSONA_ID
                              WHERE tc.AGENT_ID = %s AND tc.CONCEPT_ID = %s AND tc.SOURCE = 'PROD'{alias_sql("tc.ALIAS", aliases)[0]}
                              GROUP BY 1 ORDER BY 3 DESC""", (a, concept_id, *alias_sql("tc.ALIAS", aliases)[1])),
            "judge_metrics": judge_metrics(a), "judge_labels": judge_labels(a),
            "sources": SOURCES}


def node_filter(asset_id):
    """SQL predicate on TRACE_ASSETS ta selecting the trace-asset rows of any ontology node, plus its kind.
    lt:SV:TABLE (logical table) and t:FQN (physical table) are matched through the members that live in them."""
    if asset_id.startswith("lt:"):
        sv, lt = asset_id[3:].rsplit(":", 1)
        return ("(ta.ASSET_TYPE = 'SV_MEMBER' AND ta.PARENT_ID = %s AND ta.DETAIL:logical_table::STRING = %s)", [f"sv:{sv}", lt], "LOGICAL_TABLE")
    if asset_id.startswith("t:"):
        return ("(ta.ASSET_ID = %s OR (ta.ASSET_TYPE = 'SV_MEMBER' AND ta.DETAIL:base::STRING = %s))", [asset_id, asset_id[2:]], "PHYSICAL_TABLE")
    return ("ta.ASSET_ID = %s", [asset_id], None)


@router.get("/api/assets/360")
def asset_360(asset_id: str, agent: str = None, versions: str = "prod"):
    """Any non-concept ontology node (tool, semantic view, member, logical table, physical table, verified query, ontology
    term, ...), shaped like the concept panel: performance on eval and production, every metric, which concepts the
    questions were about (with shares), its place in the structure, and the questions that used it."""
    a = A(agent)
    aliases = scope_aliases(a, versions)
    thr = pass_threshold(a)
    pred, pp, kind = node_filter(asset_id)
    f, fp = alias_sql("b.ALIAS", aliases)
    meta = q1(f"""SELECT ASSET_ID, ANY_VALUE(ASSET_TYPE) AS ASSET_TYPE, ANY_VALUE(ASSET_NAME) AS ASSET_NAME, ANY_VALUE(ASSET_KIND) AS ASSET_KIND,
                         ANY_VALUE(PARENT_ID) AS PARENT_ID, ANY_VALUE(METHOD) AS METHOD, ANY_VALUE(DETAIL) AS DETAIL
                  FROM {FW}.TRACE_ASSETS WHERE AGENT_ID = %s AND ASSET_ID = %s GROUP BY 1""", (a, asset_id))
    if kind == "LOGICAL_TABLE":
        sv_, lt_ = asset_id[3:].rsplit(":", 1)
        meta = {"ASSET_ID": asset_id, "ASSET_TYPE": "LOGICAL_TABLE", "ASSET_NAME": lt_, "PARENT_ID": f"sv:{sv_}"}
    elif kind == "PHYSICAL_TABLE":
        meta = {**(meta or {}), "ASSET_ID": asset_id, "ASSET_TYPE": "PHYSICAL_TABLE", "ASSET_NAME": asset_id[2:]}
    sv = mem = None
    if asset_id.startswith("m:"):
        _, sv, mm = asset_id.split(":", 2)
        t, m = mm.split(".", 1)
        mem = {r["PROPERTY"]: r["VALUE"] for r in qs(f"""SELECT PROPERTY, VALUE FROM {FW}.SV_MEMBERS WHERE AGENT_ID = %s
                                                         AND SV_FQN = %s AND TABLE_NAME = %s AND MEMBER_NAME = %s""", (a, sv, t, m))}
    elif kind == "LOGICAL_TABLE":
        sv = asset_id[3:].rsplit(":", 1)[0]
    # the traces that used this node, scoped to the selected versions
    used = f"""used AS (SELECT DISTINCT ta.REQUEST_ID, b.SOURCE FROM {FW}.TRACE_ASSETS ta
                        JOIN {FW}.TRACE_BASE b ON b.AGENT_ID = ta.AGENT_ID AND b.REQUEST_ID = ta.REQUEST_ID
                        WHERE ta.AGENT_ID = %s AND {pred}{f})"""
    up = [a, *pp, *fp]
    jv_ = f"""jv AS (SELECT s.REQUEST_ID, s.METRIC, s.SCORE FROM {FW}.SCORES s
                     JOIN {FW}.JUDGE_VERSIONS v ON v.AGENT_ID = s.AGENT_ID AND v.JUDGE_VERSION_ID = s.JUDGE_VERSION_ID
                     WHERE s.AGENT_ID = %s QUALIFY v.VERSION_NO = MAX(v.VERSION_NO) OVER (PARTITION BY s.METRIC))"""
    tot = q1(f"WITH {used} SELECT COUNT(*) AS N, COUNT_IF(SOURCE = 'PROD') AS N_PROD, COUNT_IF(SOURCE = 'EVAL') AS N_EVAL FROM used", up) or {}
    # every metric, eval answers vs production answers: Cortex built-ins (eval only) and the newest judge versions (both)
    mrows = qs(f"""WITH {used}, {jv_}
        SELECT 'builtin' AS KIND, rs.METRIC, 'EVAL' AS SRC, COUNT(DISTINCT rs.REQUEST_ID) AS N, COUNT(DISTINCT IFF(rs.SCORE >= %s, rs.REQUEST_ID, NULL)) AS PASSED
        FROM used u JOIN {FW}.RUN_SCORES rs ON rs.AGENT_ID = %s AND rs.REQUEST_ID = u.REQUEST_ID AND rs.SCORE IS NOT NULL
                 AND NOT STARTSWITH(rs.METRIC, 'fw_') GROUP BY 1, 2, 3
        UNION ALL
        SELECT 'judge', jv.METRIC, u.SOURCE, COUNT(DISTINCT jv.REQUEST_ID), COUNT(DISTINCT IFF(jv.SCORE >= %s, jv.REQUEST_ID, NULL))
        FROM used u JOIN jv ON jv.REQUEST_ID = u.REQUEST_ID WHERE jv.SCORE IS NOT NULL GROUP BY 1, 2, 3""", [*up, a, thr, a, thr])
    labels = {**BUILTIN_LABELS, **judge_labels(a)}
    metrics = {}
    for r in mrows:
        m = metrics.setdefault(r["METRIC"], {"metric": r["METRIC"], "kind": r["KIND"], "label": labels.get(r["METRIC"], r["METRIC"].replace("_", " ")), "eval": None, "prod": None})
        m["eval" if r["SRC"] == "EVAL" else "prod"] = {"passed": r["PASSED"], "scored": r["N"]}
    order = list(BUILTIN_LABELS) + list(JUDGE_ORDER)
    metric_list = sorted(metrics.values(), key=lambda m: (m["kind"] != "builtin", order.index(m["metric"]) if m["metric"] in order else 99))
    ev = (metrics.get("answer_correctness") or {}).get("eval") or {"passed": 0, "scored": 0}
    pr = (metrics.get("answer_correctness_rf") or {}).get("prod") or {"passed": 0, "scored": 0}
    # which business concepts the questions that used it were about
    concepts = qs(f"""WITH {used}
        SELECT c.CONCEPT_ID, c.NAME, COUNT(DISTINCT u.REQUEST_ID) AS N, COUNT(DISTINCT IFF(u.SOURCE = 'PROD', u.REQUEST_ID, NULL)) AS N_PROD
        FROM used u JOIN {FW}.V_TRACE_CONCEPT_SOURCE s ON s.AGENT_ID = %s AND s.REQUEST_ID = u.REQUEST_ID AND s.SOURCE = 'ASKED'
        JOIN {FW}.CONCEPTS c ON c.AGENT_ID = s.AGENT_ID AND c.CONCEPT_ID = s.CONCEPT_ID AND c.LAYER = 'business'
        GROUP BY 1, 2 ORDER BY N DESC LIMIT 15""", [*up, a])
    for c in concepts:
        c["SHARE"] = c["N"] / tot["N"] if tot.get("N") else 0
    # where it sits: the members in a logical/physical table, the logical tables of a semantic view, the views a tool queried
    sq = {
        "LOGICAL_TABLE": ("ta.ASSET_ID", "ANY_VALUE(SPLIT_PART(ta.ASSET_NAME, '.', -1))", "ANY_VALUE(LOWER(ta.ASSET_KIND))", pred, pp),
        "PHYSICAL_TABLE": ("ta.ASSET_ID", "ANY_VALUE(SPLIT_PART(ta.ASSET_NAME, '.', -1))", "ANY_VALUE(LOWER(ta.ASSET_KIND))",
                           "(ta.ASSET_TYPE = 'SV_MEMBER' AND ta.DETAIL:base::STRING = %s)", [asset_id[2:]]),
        "sv": ("'lt:' || SPLIT_PART(ta.PARENT_ID, ':', 2) || ':' || ta.DETAIL:logical_table::STRING", "ANY_VALUE(ta.DETAIL:logical_table::STRING)",
               "'logical table'", "(ta.ASSET_TYPE = 'SV_MEMBER' AND ta.PARENT_ID = %s)", [asset_id]),
        "tool": ("ta.ASSET_ID", "ANY_VALUE(SPLIT_PART(ta.ASSET_NAME, '.', -1))", "'semantic view'", "(ta.ASSET_TYPE = 'SEMANTIC_VIEW' AND ta.PARENT_ID = %s)", [asset_id]),
    }.get(kind or asset_id.split(":", 1)[0])
    structure = []
    if sq:
        sid, sname, skind, spred, sp = sq
        structure = [{"id": r["ID"], "name": r["NAME"], "kind": r["KIND"] or "", "n": r["N"]} for r in qs(f"""
            SELECT {sid} AS ID, {sname} AS NAME, {skind} AS KIND, COUNT(DISTINCT ta.REQUEST_ID) AS N
            FROM {FW}.TRACE_ASSETS ta JOIN {FW}.TRACE_BASE b ON b.AGENT_ID = ta.AGENT_ID AND b.REQUEST_ID = ta.REQUEST_ID
            WHERE ta.AGENT_ID = %s AND {spred}{f} GROUP BY 1 ORDER BY N DESC LIMIT 25""", [a, *sp, *fp]) if r["ID"]]
    parents = []
    d_ = jv(meta.get("DETAIL")) if meta and meta.get("DETAIL") else {}
    if asset_id.startswith("m:") and d_:
        if d_.get("logical_table"):
            parents.append({"id": f"lt:{sv}:{d_['logical_table']}", "name": d_["logical_table"], "kind": "logical table"})
        if d_.get("base"):
            parents.append({"id": f"t:{d_['base']}", "name": d_["base"].split(".")[-1], "kind": "physical table"})
    if sv and not asset_id.startswith("sv:"):
        parents.append({"id": f"sv:{sv}", "name": sv.split(".")[-1], "kind": "semantic view"})
    if kind == "LOGICAL_TABLE":
        base = q1(f"""SELECT ANY_VALUE(ta.DETAIL:base::STRING) AS B FROM {FW}.TRACE_ASSETS ta WHERE ta.AGENT_ID = %s AND {pred}""", [a, *pp]) or {}
        if base.get("B"):
            parents.insert(0, {"id": f"t:{base['B']}", "name": base["B"].split(".")[-1], "kind": "physical table"})
    traces = qs(f"""WITH {used}, {jv_}
        SELECT u.REQUEST_ID, b.START_TS, b.ALIAS, u.SOURCE, LEFT(t.QUESTION, 300) AS QUESTION,
               (SELECT MAX(SCORE) FROM {FW}.RUN_SCORES rs WHERE rs.AGENT_ID = %s AND rs.REQUEST_ID = u.REQUEST_ID AND rs.METRIC = 'answer_correctness') AS AC,
               (SELECT MAX(SCORE) FROM jv WHERE jv.REQUEST_ID = u.REQUEST_ID AND jv.METRIC = 'answer_correctness_rf') AS JC
        FROM used u JOIN {FW}.TRACE_BASE b ON b.AGENT_ID = %s AND b.REQUEST_ID = u.REQUEST_ID
        JOIN {FW}.V_TRACES t ON t.AGENT_ID = b.AGENT_ID AND t.REQUEST_ID = u.REQUEST_ID
        ORDER BY b.START_TS DESC LIMIT 30""", [*up, a, a, a])
    return {"asset": meta or {"ASSET_ID": asset_id}, "sv": sv, "member": mem, "pass_threshold": thr, "prod_alias": prod_alias(a),
            "totals": tot, "performance": {"eval": ev, "prod": pr}, "metrics": metric_list, "concepts": concepts,
            "structure": structure, "parents": parents, "traces": traces, "versions": "all" if not aliases else "prod"}


def asset_pass(a, aliases):
    """{asset_id: {traces, prod, passed, scored}} - distinct traces that used the asset, and eval-run records among them."""
    f, fp = alias_sql("b.ALIAS", aliases)
    return {r["ASSET_ID"]: r for r in qs(f"""
        WITH ac AS (SELECT REQUEST_ID, MAX(SCORE) AS AC FROM {FW}.RUN_SCORES WHERE AGENT_ID = %s AND METRIC = 'answer_correctness' GROUP BY 1)
        SELECT ta.ASSET_ID, COUNT(DISTINCT ta.REQUEST_ID) AS TRACES, COUNT(DISTINCT IFF(b.SOURCE = 'PROD', ta.REQUEST_ID, NULL)) AS PROD,
               COUNT(DISTINCT IFF(ac.AC IS NOT NULL, ta.REQUEST_ID, NULL)) AS SCORED,
               COUNT(DISTINCT IFF(ac.AC >= %s, ta.REQUEST_ID, NULL)) AS PASSED
        FROM {FW}.TRACE_ASSETS ta JOIN {FW}.TRACE_BASE b ON b.AGENT_ID = ta.AGENT_ID AND b.REQUEST_ID = ta.REQUEST_ID
        LEFT JOIN ac ON ac.REQUEST_ID = ta.REQUEST_ID
        WHERE ta.AGENT_ID = %s{f} GROUP BY 1""", (a, pass_threshold(a), a, *fp))}


MAP_ASSETS = {"VERIFIED_QUERY", "ONTOLOGY_TERM", "SENSE"}


@router.get("/api/ontology/map")
def ontology_map(agent: str = None, versions: str = "prod", min_share: float = 0.3):
    """Two-column view: data assets (grouped by semantic view / Business Ontology / Cortex Sense) -> business concepts.
    One number per item: eval questions passed out of scored, on the selected version(s)."""
    a = A(agent)
    aliases = scope_aliases(a, versions)
    cov = scoped_coverage(a, aliases)
    ap = asset_pass(a, aliases)
    palias = prod_alias(a)
    # "fails most" is judged on the eval questions written for the concept, on the production version only, so the
    # flag does not swing with the version toggle or with answers that merely touched the concept.
    es = eval_set_status(a)  # flag is judged on production, whatever the version toggle
    concepts = []
    for c in qs(f"SELECT CONCEPT_ID, NAME, DESCRIPTION, BINDING FROM {FW}.CONCEPTS WHERE AGENT_ID = %s "
                f"AND LAYER = 'business' AND STATUS <> 'retired' ORDER BY NAME", (a,)):
        v = cov.get(c["CONCEPT_ID"]) or {}
        concepts.append({"id": c["CONCEPT_ID"], "name": c["NAME"], "description": c["DESCRIPTION"],
                         "prod_questions": v.get("PROD_TRACES") or 0,
                         "eval_rows": (es["concepts"].get(c["CONCEPT_ID"]) or {}).get("questions", 0),  # questions in the eval set
                         "prod_written": (lambda x: {"passed": x.get("correct", 0), "scored": x.get("questions", 0)})(
                             ((es["concepts"].get(c["CONCEPT_ID"]) or {}).get("by_alias") or {}).get(palias) or {}),
                         "binding": c.get("BINDING")})
    ids = {c["id"] for c in concepts}
    links, practice = [], {}
    ca = [x for x in concept_assets(a, aliases) if x["CONCEPT_ID"] in ids]
    # Agents whose semantic views have no metrics (answers are built from dimensions/facts) fall back to any member that
    # answers at least half of a concept's questions, so the map is not empty.
    has_named = any(x["ASSET_TYPE"] in MAP_ASSETS or (x["ASSET_TYPE"] == "SV_MEMBER" and x["ASSET_KIND"] == "METRIC") for x in ca)
    for x in ca:
        practice.setdefault(x["CONCEPT_ID"], set()).add(x["ASSET_ID"])
        if has_named:
            keep, share = x["ASSET_TYPE"] in MAP_ASSETS or (x["ASSET_TYPE"] == "SV_MEMBER" and x["ASSET_KIND"] == "METRIC"), min_share
        else:
            keep, share = x["ASSET_TYPE"] == "SV_MEMBER", max(min_share, 0.5)
        if keep and x["N"] >= 2 and (x["SHARE"] or 0) >= share:
            links.append({"asset": x["ASSET_ID"], "concept": x["CONCEPT_ID"], "traces": x["N"], "type": x["ASSET_TYPE"],
                          "name": x["ASSET_NAME"], "kind": x["ASSET_KIND"], "parent": x["PARENT_ID"]})
    for c in concepts:
        c.pop("binding", None)
        flags = []
        if c["prod_questions"] and not c["eval_rows"]:
            flags.append("No eval questions")
        e = c["prod_written"]
        if e["scored"] >= 3 and e["passed"] / e["scored"] < 0.6:
            flags.append("Fails most evals")
        c["flags"] = flags
        c["answered_by"] = [l["asset"] for l in links if l["concept"] == c["id"]]
    groups = {}
    for l in links:
        if l["asset"] in {i["id"] for g in groups.values() for i in g["items"]}:
            continue
        if l["type"] == "SV_MEMBER" or l["type"] == "VERIFIED_QUERY":
            sv = (l["parent"] or "").replace("sv:", "")
            gid, label, kind = f"sv:{sv}", sv.split(".")[-1], "semantic_view"
        elif l["type"] == "ONTOLOGY_TERM":
            gid, label, kind = "bo", "Business Ontology", "ontology"
        else:
            gid, label, kind = "sense", "Cortex Sense", "sense"
        g = groups.setdefault(gid, {"id": gid, "label": label, "kind": kind, "items": []})
        name = l["name"].split(".")[-1] if l["type"] == "SV_MEMBER" else l["name"]
        st = ap.get(l["asset"]) or {}
        g["items"].append({"id": l["asset"], "name": name, "full_name": l["name"],
                           "type": (l["kind"] or "member").lower() if l["type"] == "SV_MEMBER" else "verified query" if l["type"] == "VERIFIED_QUERY"
                           else "ontology term" if l["type"] == "ONTOLOGY_TERM" else "context lookup",
                           "traces": st.get("TRACES") or 0, "evals": {"passed": st.get("PASSED") or 0, "scored": st.get("SCORED") or 0}})
    order = {"semantic_view": 0, "ontology": 1, "sense": 2}
    out_groups = sorted(groups.values(), key=lambda g: (order[g["kind"]], g["label"]))
    for g in out_groups:
        g["items"].sort(key=lambda i: (i["type"] != "metric", -i["traces"]))
    concepts.sort(key=lambda c: (-len(c["flags"]), -c["prod_questions"], c["name"]))
    rels = qs(f"""SELECT SRC_CONCEPT, DST_CONCEPT, REL FROM {FW}.CONCEPT_LINKS WHERE AGENT_ID = %s""", (a,))
    concept_links = [{"src": r["SRC_CONCEPT"], "dst": r["DST_CONCEPT"], "rel": r["REL"]} for r in rels
                     if r["SRC_CONCEPT"] in ids and r["DST_CONCEPT"] in ids and r["SRC_CONCEPT"] != r["DST_CONCEPT"]]
    prod_run = next((v for v in es["versions"] if v["alias"] == palias), None)
    return {"concepts": concepts, "groups": out_groups, "links": links, "concept_links": concept_links, "prod_alias": prod_alias(a),
            "eval_set": {**es["current"], "prod_run": prod_run},
            "versions": "all" if not aliases else "prod", "pass_threshold": pass_threshold(a)}


ROLE_PRED = {"measure": "measured by", "filter": "filtered by", "group": "broken down by", "select": "returns"}


@router.get("/api/ontology/relations")
def ontology_relations(concept_id: str, agent: str = None, versions: str = "prod", min_share: float = 0.1):
    """Typed ontology triples around one business concept, mined from the tool calls of the traces that asked about it:
    concept -asked via-> tool -queried-> semantic view; concept -measured by / filtered by / broken down by / returns->
    member -in-> logical table -backed by-> physical table; concept -defined by-> Business Ontology term; -answered with->
    verified query; plus declared ontology relationships. Each concept edge carries traces and eval passes."""
    a = A(agent)
    aliases = scope_aliases(a, versions)
    thr = pass_threshold(a)
    al = {f"al{i}": x for i, x in enumerate(aliases or [])}
    tf = f" AND b.ALIAS IN ({', '.join(f'%({k})s' for k in al)})" if al else ""
    base = f"""ct AS (SELECT DISTINCT s.REQUEST_ID, b.SOURCE FROM {FW}.V_TRACE_CONCEPT_SOURCE s
                      JOIN {FW}.TRACE_BASE b ON b.AGENT_ID = s.AGENT_ID AND b.REQUEST_ID = s.REQUEST_ID
                      WHERE s.AGENT_ID = %(a)s AND s.CONCEPT_ID = %(c)s AND s.SOURCE = 'ASKED'{tf}),
               ac AS (SELECT REQUEST_ID, MAX(SCORE) AS AC FROM {FW}.RUN_SCORES
                      WHERE AGENT_ID = %(a)s AND METRIC = 'answer_correctness' GROUP BY 1)"""
    params = {"a": a, "c": concept_id, "t": thr, **al}
    tot = q1(f"""WITH {base} SELECT COUNT(*) AS N, COUNT_IF(SOURCE = 'PROD') AS N_PROD, COUNT(ac.AC) AS N_AC,
                 COUNT_IF(ac.AC >= %(t)s) AS PASSED FROM ct LEFT JOIN ac USING (REQUEST_ID)""", params) or {}
    rows = qs(f"""WITH {base}
        SELECT ta.ASSET_TYPE, ta.ASSET_ID, ANY_VALUE(ta.ASSET_NAME) AS ASSET_NAME, ANY_VALUE(ta.ASSET_KIND) AS ASSET_KIND,
               ANY_VALUE(ta.PARENT_ID) AS PARENT_ID, COALESCE(r.VALUE::STRING, '') AS ROLE,
               ANY_VALUE(ta.DETAIL:logical_table::STRING) AS LOGICAL_TABLE, ANY_VALUE(ta.DETAIL:base::STRING) AS BASE,
               COUNT(DISTINCT ta.REQUEST_ID) AS N, COUNT(DISTINCT IFF(ct.SOURCE = 'PROD', ta.REQUEST_ID, NULL)) AS N_PROD,
               COUNT(DISTINCT IFF(ac.AC IS NOT NULL, ta.REQUEST_ID, NULL)) AS SCORED,
               COUNT(DISTINCT IFF(ac.AC >= %(t)s, ta.REQUEST_ID, NULL)) AS PASSED
        FROM ct JOIN {FW}.TRACE_ASSETS ta ON ta.AGENT_ID = %(a)s AND ta.REQUEST_ID = ct.REQUEST_ID
        LEFT JOIN ac ON ac.REQUEST_ID = ct.REQUEST_ID,
        LATERAL FLATTEN(INPUT => COALESCE(ta.DETAIL:roles, ARRAY_CONSTRUCT('')), OUTER => TRUE) r
        GROUP BY 1, 2, 6""", params)
    n = tot.get("N") or 0
    c = q1(f"SELECT CONCEPT_ID, NAME, DESCRIPTION, BINDING FROM {FW}.CONCEPTS WHERE AGENT_ID = %s AND CONCEPT_ID = %s", (a, concept_id)) or {}
    governed = {r["ASSET_ID"]: r["METHOD"] for r in qs(f"SELECT ASSET_ID, METHOD FROM {FW}.ASSET_CONCEPT WHERE AGENT_ID = %s AND CONCEPT_ID = %s", (a, concept_id))}
    nodes, triples = {}, []

    def node(i, label, typ, **kw):
        nodes.setdefault(i, {"id": i, "label": label, "type": typ, **kw})

    def edge(s_, pred, o, x=None, structural=False):
        e = {"s": s_, "p": pred, "o": o, "structural": structural}
        if x:
            e.update(traces=x["N"], prod=x["N_PROD"], share=x["N"] / n if n else 0, passed=x["PASSED"], scored=x["SCORED"],
                     governed=governed.get(x["ASSET_ID"]))
        triples.append(e)

    cid = f"c:{concept_id}"
    node(cid, c.get("NAME") or concept_id, "concept", focus=True)
    keep = lambda x: x["N"] >= 2 and (x["N"] / n if n else 0) >= min_share  # noqa: E731
    for x in sorted(rows, key=lambda r: -r["N"]):
        t, aid = x["ASSET_TYPE"], x["ASSET_ID"]
        if t == "TOOL" and keep(x):
            node(aid, x["ASSET_NAME"], "tool", kind=x["ASSET_KIND"])
            edge(cid, "asked via", aid, x)
        elif t == "SEMANTIC_VIEW" and keep(x):
            node(aid, x["ASSET_NAME"], "semantic view")
            if x["PARENT_ID"]:
                node(x["PARENT_ID"], x["PARENT_ID"].split(":", 1)[-1], "tool")
                edge(x["PARENT_ID"], "queried", aid, structural=True)
        elif t == "SV_MEMBER" and x["ROLE"] and (keep(x) or aid in governed):
            name = x["ASSET_NAME"].split(".", 1)[-1]
            node(aid, name, (x["ASSET_KIND"] or "member").lower())
            edge(cid, ROLE_PRED.get(x["ROLE"], x["ROLE"]), aid, x)
            if x["LOGICAL_TABLE"]:
                lt = f"lt:{(x['PARENT_ID'] or '').split(':', 1)[-1]}:{x['LOGICAL_TABLE']}"
                node(lt, x["LOGICAL_TABLE"], "logical table")
                edge(aid, "in", lt, structural=True)
                if x["PARENT_ID"]:
                    node(x["PARENT_ID"], x["PARENT_ID"].split(".")[-1], "semantic view")
                    edge(lt, "part of", x["PARENT_ID"], structural=True)
                if x["BASE"]:
                    node(f"t:{x['BASE']}", x["BASE"].split(".")[-1], "physical table", fqn=x["BASE"])
                    edge(lt, "backed by", f"t:{x['BASE']}", structural=True)
        elif t == "ONTOLOGY_TERM" and (keep(x) or aid in governed):
            node(aid, x["ASSET_NAME"], "ontology term")
            edge(cid, "defined by", aid, x)
        elif t == "VERIFIED_QUERY" and keep(x):
            node(aid, x["ASSET_NAME"], "verified query")
            edge(cid, "answered with", aid, x)
        elif t in ("SENSE", "SEARCH") and keep(x):
            node(aid, x["ASSET_NAME"], "context lookup")
            edge(cid, "looked up in", aid, x)
        elif t == "CHART" and keep(x):
            node(aid, x["ASSET_NAME"], "chart")
            edge(cid, "charted with", aid, x)
    # declared binding (bootstrap) - shown even when traces never used it
    b = c.get("BINDING") if isinstance(c.get("BINDING"), dict) else {}
    bm = b.get("metric") or b.get("member")
    if b.get("sv") and bm:
        did = f"m:{b['sv'].upper()}:{bm.upper()}"
        node(did, bm.split(".")[-1], "declared member")
        # match on TABLE.MEMBER: the binding may name a different semantic view than the one the agent queried
        used = any(t_["o"] == did or t_["o"].upper().endswith(":" + bm.upper()) for t_ in triples)
        triples.append({"s": cid, "p": "declared as", "o": did, "structural": True, "declared_used": used})
    # ontology relationships to other concepts, and concepts co-asked in the same questions
    names = {r["CONCEPT_ID"]: r["NAME"] for r in qs(f"SELECT CONCEPT_ID, NAME FROM {FW}.CONCEPTS WHERE AGENT_ID = %s AND LAYER = 'business'", (a,))}
    for r in qs(f"""SELECT SRC_CONCEPT, DST_CONCEPT, REL FROM {FW}.CONCEPT_LINKS
                    WHERE AGENT_ID = %s AND (SRC_CONCEPT = %s OR DST_CONCEPT = %s)""", (a, concept_id, concept_id)):
        other = r["DST_CONCEPT"] if r["SRC_CONCEPT"] == concept_id else r["SRC_CONCEPT"]
        if other in names and other != concept_id:
            node(f"c:{other}", names[other], "concept")
            triples.append({"s": f"c:{r['SRC_CONCEPT']}", "p": REL_PRED.get(r["REL"], r["REL"].lower().replace("_", " ")),
                            "o": f"c:{r['DST_CONCEPT']}", "structural": True, "declared": True})
    for r in qs(f"""WITH {base} SELECT s.CONCEPT_ID, COUNT(DISTINCT s.REQUEST_ID) AS N FROM ct
                    JOIN {FW}.V_TRACE_CONCEPT_SOURCE s ON s.AGENT_ID = %(a)s AND s.REQUEST_ID = ct.REQUEST_ID AND s.SOURCE = 'ASKED'
                    WHERE s.CONCEPT_ID <> %(c)s GROUP BY 1 ORDER BY 2 DESC LIMIT 6""", params):
        if r["CONCEPT_ID"] in names and n and r["N"] / n >= 0.2:
            node(f"c:{r['CONCEPT_ID']}", names[r["CONCEPT_ID"]], "concept")
            triples.append({"s": cid, "p": "asked together with", "o": f"c:{r['CONCEPT_ID']}", "traces": r["N"], "share": r["N"] / n})
    seen, uniq = set(), []
    for t_ in triples:
        k = (t_["s"], t_["p"], t_["o"])
        if k not in seen:
            seen.add(k)
            uniq.append(t_)
    return {"concept": {"id": concept_id, "name": c.get("NAME"), "description": c.get("DESCRIPTION")},
            "totals": tot, "nodes": list(nodes.values()), "triples": uniq, "pass_threshold": thr,
            "prod_alias": prod_alias(a), "versions": "all" if not aliases else "prod"}


REL_PRED = {"PARENT_OF": "parent of", "CONFUSABLE_WITH": "often confused with", "RELATED": "related to",
            "GOVERNED_BY": "governed by", "ANSWERED_BY": "answered by"}


@router.get("/api/pipeline")
def pipeline(agent: str = None, versions: str = "prod"):
    """Live numbers for each pipeline stage, plus one real production trace followed end to end."""
    a = A(agent)
    aliases = scope_aliases(a, versions)
    f, fp = alias_sql("b.ALIAS", aliases)
    base = f"FROM {FW}.TRACE_BASE b WHERE b.AGENT_ID = %s{f}"
    k = q1(f"""SELECT COUNT(*) AS TRACES, COUNT_IF(b.SOURCE = 'PROD') AS PROD, COUNT_IF(b.SOURCE = 'EVAL') AS EVAL,
                      COUNT_IF(b.FEEDBACK_POSITIVE IS NOT NULL) AS FEEDBACK {base}""", (a, *fp))
    ids = f"SELECT b.REQUEST_ID {base}"
    k["EVENTS"] = (q1(f"SELECT COUNT(*) AS N FROM {FW}.V_EVENTS WHERE AGENT_ID = %s", (a,)) or {}).get("N")
    k.update(q1(f"""SELECT COUNT(*) AS INTENTS, COUNT(DISTINCT SOURCE_ID) AS INTENT_TRACES FROM {FW}.INTENT_CANDIDATES
                    WHERE AGENT_ID = %s AND SOURCE = 'TRACE' AND SOURCE_ID IN ({ids})""", (a, a, *fp)))
    k.update(q1(f"""SELECT COUNT(DISTINCT SOURCE_ID) AS MAPPED, COUNT(DISTINCT CONCEPT_ID) AS CONCEPTS_HIT,
                           COUNT(DISTINCT IFF(N > 1, SOURCE_ID, NULL)) AS MULTI FROM (
                      SELECT SOURCE_ID, CONCEPT_ID, COUNT(DISTINCT IFF(LAYER = 'business', CONCEPT_ID, NULL)) OVER (PARTITION BY SOURCE_ID) AS N
                      FROM {FW}.CONCEPT_MAP WHERE AGENT_ID = %s AND SOURCE = 'TRACE' AND SOURCE_ID IN ({ids}))""", (a, a, *fp)))
    k.update(q1(f"""SELECT COUNT(DISTINCT REQUEST_ID) AS ASSET_TRACES, COUNT(DISTINCT ASSET_ID) AS ASSETS,
                           COUNT(DISTINCT IFF(ASSET_TYPE = 'SV_MEMBER' AND ASSET_KIND = 'METRIC', ASSET_ID, NULL)) AS METRICS
                    FROM {FW}.TRACE_ASSETS WHERE AGENT_ID = %s AND REQUEST_ID IN ({ids})""", (a, a, *fp)))
    k.update(q1(f"""SELECT (SELECT MAX(DATASET_VERSION) FROM {FW}.DATASET_VERSIONS WHERE AGENT_ID = %(a)s) AS DATASET_VERSION,
                           (SELECT COUNT(*) FROM {FW}.V_LATEST_ROWS WHERE AGENT_ID = %(a)s) AS EVAL_ROWS,
                           (SELECT COUNT(*) FROM {FW}.RUNS WHERE AGENT_ID = %(a)s) AS EVAL_RUNS,
                           (SELECT COUNT(*) FROM {FW}.SUGGESTED_QUESTIONS WHERE AGENT_ID = %(a)s AND STATUS = 'suggested') AS SUGGESTED,
                           (SELECT COUNT(*) FROM {FW}.SUGGESTED_QUESTIONS WHERE AGENT_ID = %(a)s AND STATUS = 'accepted') AS ACCEPTED""",
                {"a": a}))
    cov = scoped_coverage(a, aliases)
    es = eval_set_status(a)
    k["EVAL_ROWS"] = es["current"]["questions"]
    k["EVAL_RUNS"] = len(es["versions"])  # agent versions with a complete run of the eval set
    k["PROD_RUN"] = next((v for v in es["versions"] if v["alias"] == es["prod_alias"]), None)
    # gap = production asks about it, and no question in the current eval set is about it
    for cid, v in cov.items():
        v["COVERAGE_STATUS"] = ("UNCOVERED" if v.get("PROD_TRACES") and not (es["concepts"].get(cid) or {}).get("questions")
                                else v.get("COVERAGE_STATUS"))
    k["UNCOVERED"] = sum(1 for v in cov.values() if v.get("COVERAGE_STATUS") == "UNCOVERED")
    k["BUSINESS_CONCEPTS"] = (q1(f"SELECT COUNT(*) AS N FROM {FW}.CONCEPTS WHERE AGENT_ID = %s AND LAYER = 'business'", (a,)) or {}).get("N")
    # example questions to trace: recent production traces that touched several business concepts and a semantic-view metric
    examples = qs(f"""SELECT b.REQUEST_ID, ANY_VALUE(t.QUESTION) AS QUESTION FROM {FW}.TRACE_BASE b
                JOIN {FW}.V_TRACES t ON t.AGENT_ID = b.AGENT_ID AND t.REQUEST_ID = b.REQUEST_ID
                JOIN {FW}.CONCEPT_MAP m ON m.AGENT_ID = b.AGENT_ID AND m.SOURCE = 'TRACE' AND m.SOURCE_ID = b.REQUEST_ID AND m.LAYER = 'business'
                JOIN {FW}.TRACE_ASSETS ta ON ta.AGENT_ID = b.AGENT_ID AND ta.REQUEST_ID = b.REQUEST_ID AND ta.ASSET_TYPE = 'SV_MEMBER'
                WHERE b.AGENT_ID = %s AND b.SOURCE = 'PROD'{f} AND t.QUESTION IS NOT NULL AND t.N_SQL > 0
                GROUP BY 1 ORDER BY COUNT(DISTINCT IFF(ta.ASSET_KIND = 'METRIC', ta.ASSET_ID, NULL)) > 0 DESC,
                         COUNT(DISTINCT m.CONCEPT_ID) BETWEEN 2 AND 4 DESC, MAX(b.START_TS) DESC LIMIT 5""", (a, *fp))
    gaps = sorted([{"CONCEPT_ID": cid, "NAME": v.get("CONCEPT_NAME"), "PROD": v.get("PROD_TRACES")} for cid, v in cov.items()
                   if v.get("COVERAGE_STATUS") == "UNCOVERED" and v.get("LAYER", "business") == "business"], key=lambda x: -(x["PROD"] or 0))
    top_assets = sorted((x for x in asset_pass(a, aliases).items()), key=lambda kv: -kv[1]["TRACES"])
    names = {r["ASSET_ID"]: r for r in qs(f"""SELECT ASSET_ID, ANY_VALUE(ASSET_TYPE) AS ASSET_TYPE, ANY_VALUE(ASSET_KIND) AS ASSET_KIND,
                                                    ANY_VALUE(ASSET_NAME) AS ASSET_NAME FROM {FW}.TRACE_ASSETS WHERE AGENT_ID = %s GROUP BY 1""", (a,))}
    # semantic-view members (metrics, dimensions, facts), verified queries and ontology terms: what the answer was built from
    top = [{**names[i], **v} for i, v in top_assets if i in names
           and names[i]["ASSET_TYPE"] in ("SV_MEMBER", "VERIFIED_QUERY", "ONTOLOGY_TERM", "SENSE")][:8]
    example = None
    return {"counts": k, "examples": examples, "gaps": gaps, "top_assets": top, "prod_alias": prod_alias(a),
            "versions": "all" if not aliases else "prod", "pass_threshold": pass_threshold(a)}


@router.get("/api/pipeline/trace")
def pipeline_trace(request_id: str, agent: str = None, versions: str = "prod"):
    """One production question followed through every stage: trace -> intents -> concepts -> what answered -> evals -> gap."""
    a = A(agent)
    aliases = scope_aliases(a, versions)
    rid = request_id
    t = q1(f"SELECT REQUEST_ID, START_TS, ALIAS, QUESTION, LEFT(ANSWER, 500) AS ANSWER, TOOLS_USED, N_SQL, DURATION_MS FROM {FW}.V_TRACES "
           f"WHERE AGENT_ID = %s AND REQUEST_ID = %s", (a, rid))
    if not t:
        raise HTTPException(404, "trace not found")
    fb = q1(f"SELECT BOOLAND_AGG(POSITIVE) AS POSITIVE FROM {FW}.V_FEEDBACK WHERE AGENT_ID = %s AND REQUEST_ID = %s", (a, rid))
    intents = qs(f"SELECT INTENT_TEXT, EVIDENCE_SPAN FROM {FW}.INTENT_CANDIDATES WHERE AGENT_ID = %s AND SOURCE = 'TRACE' "
                 f"AND SOURCE_ID = %s ORDER BY CANDIDATE_ID LIMIT 8", (a, rid))
    concepts = qs(f"""SELECT m.CONCEPT_ID, ANY_VALUE(c.NAME) AS NAME, ANY_VALUE(m.LAYER) AS LAYER, MAX(m.CONFIDENCE) AS CONFIDENCE
                      FROM {FW}.CONCEPT_MAP m JOIN {FW}.CONCEPTS c ON c.AGENT_ID = m.AGENT_ID AND c.CONCEPT_ID = m.CONCEPT_ID
                      WHERE m.AGENT_ID = %s AND m.SOURCE = 'TRACE' AND m.SOURCE_ID = %s GROUP BY 1 ORDER BY 3, 2""", (a, rid))
    used = qs(f"""SELECT ASSET_ID, ASSET_TYPE, ASSET_KIND, ASSET_NAME, PARENT_ID FROM {FW}.TRACE_ASSETS WHERE AGENT_ID = %s AND REQUEST_ID = %s
                  AND ASSET_TYPE IN ('SEMANTIC_VIEW', 'SV_MEMBER', 'BASE_TABLE', 'VERIFIED_QUERY', 'ONTOLOGY_TERM', 'SENSE', 'TOOL', 'CHART')
                  ORDER BY DECODE(ASSET_KIND, 'METRIC', 0, 'DIMENSION', 1, 'FACT', 2, 3), ASSET_TYPE, ASSET_NAME""", (a, rid))
    # the query that computed the answer (Cortex Analyst SQL), not glossary / metadata lookups
    sql = q1(f"""SELECT SQL_TEXT FROM {FW}.V_TRACE_STEPS WHERE AGENT_ID = %s AND REQUEST_ID = %s AND SQL_TEXT IS NOT NULL
                 AND SQL_TEXT NOT ILIKE '%%GET_GLOSSARY_TERM%%'
                 ORDER BY IFF(TOOL_NAME IS NOT NULL, 0, 1), START_TIMESTAMP LIMIT 1""", (a, rid))
    cov = scoped_coverage(a, aliases)
    es = eval_set_status(a)
    pa = prod_alias(a)
    for c in concepts:
        v = cov.get(c["CONCEPT_ID"]) or {}
        pq = ((es["concepts"].get(c["CONCEPT_ID"]) or {}).get("by_alias") or {}).get(pa) or {}
        c.update(EVAL_ROWS=(es["concepts"].get(c["CONCEPT_ID"]) or {}).get("questions", 0),
                 EVALS={"passed": pq.get("correct", 0), "scored": pq.get("questions", 0)}, EVAL_SET=es["current"]["version"],
                 STATUS=v.get("COVERAGE_STATUS"),
                 PROD=v.get("PROD_TRACES") or 0)
    biz = [c["CONCEPT_ID"] for c in concepts if c["LAYER"] == "business"]
    sugg = qs(f"""SELECT s.CONCEPT_ID, c.NAME AS CONCEPT_NAME, s.QUESTION, s.STATUS, s.DATASET_VERSION FROM {FW}.SUGGESTED_QUESTIONS s
                  LEFT JOIN {FW}.CONCEPTS c ON c.AGENT_ID = s.AGENT_ID AND c.CONCEPT_ID = s.CONCEPT_ID
                  WHERE s.AGENT_ID = %s AND s.STATUS IN ('suggested', 'accepted')
                    AND ARRAY_CONTAINS(s.CONCEPT_ID::VARIANT, PARSE_JSON(%s)) ORDER BY s.CREATED_AT DESC LIMIT 4""",
              (a, json.dumps(biz))) if biz else []
    who = q1(f"""SELECT pp.NAME, p.METHOD FROM {FW}.TRACE_PERSONA p
                 JOIN {FW}.PERSONAS pp ON pp.AGENT_ID = p.AGENT_ID AND pp.PERSONA_ID = p.PERSONA_ID
                 WHERE p.AGENT_ID = %s AND p.REQUEST_ID = %s""", (a, rid))
    return {"trace": {**t, "FEEDBACK_POSITIVE": fb.get("POSITIVE"), "PERSONA": who.get("NAME"), "PERSONA_METHOD": who.get("METHOD")},
            "intents": intents, "concepts": concepts, "assets": used,
            "sql": (sql or {}).get("SQL_TEXT"), "suggestions": sugg, "pass_threshold": pass_threshold(a)}


@router.get("/api/heatmap")
def heatmap(agent: str = None, versions: str = "prod", persona: str = None):
    """Concept x agent version: questions of the eval set about the concept that were correct, from each version's latest
    complete run of the eval set (eval_set_status). Versions without a complete run are listed, not shown."""
    a = A(agent)
    palias = prod_alias(a)
    scope = scope_aliases(a, versions)
    sc = alias_scores(a)
    es = eval_set_status(a, scope)
    aliases = [v["alias"] for v in es["versions"]]
    cov = scoped_coverage(a, scope)
    tf, tfp = alias_sql("ALIAS", scope)
    jms = judge_metrics(a)
    cols = ", ".join(f"AVG(SCORES:{m}::FLOAT) AS {m.upper()}" for m in jms)
    judge = {r["CONCEPT_ID"]: r for r in qs(f"""SELECT CONCEPT_ID, {cols} FROM (
                    SELECT DISTINCT CONCEPT_ID, REQUEST_ID, SCORES FROM {FW}.TRACE_CONCEPT
                    WHERE AGENT_ID = %s AND SOURCE = 'PROD' AND SCORES IS NOT NULL{tf}) GROUP BY 1""", (a, *tfp))}
    sug = {r["CONCEPT_ID"]: r["N"] for r in qs(f"SELECT CONCEPT_ID, COUNT(*) AS N FROM {FW}.SUGGESTED_QUESTIONS "
                                               f"WHERE AGENT_ID = %s AND STATUS = 'suggested' GROUP BY 1", (a,))}
    frozen = {r["METRIC"] for r in qs(f"SELECT DISTINCT METRIC FROM {FW}.JUDGE_VERSIONS WHERE AGENT_ID = %s AND STATUS = 'frozen'", (a,))}
    rows = []
    for c in qs(f"SELECT CONCEPT_ID, NAME, LAYER FROM {FW}.CONCEPTS WHERE AGENT_ID = %s AND STATUS <> 'retired' ORDER BY LAYER, NAME", (a,)):
        k = cov.get(c["CONCEPT_ID"]) or {}
        v = {**c, **{x: k.get(x) for x in ("PROD_TRACES", "PROD_SHARE", "EVAL_ROWS", "EVAL_SHARE", "COVERAGE_STATUS", "PROD_RF",
                                            "PROD_FRICTION_RATE")}}
        s = sc.get(v["CONCEPT_ID"], {})
        h, src = concept_health(v, s, palias)
        j = judge.get(v["CONCEPT_ID"], {})
        rows.append({**v, "HEALTH": h, "HEALTH_SOURCE": src, "SUGGESTIONS": sug.get(v["CONCEPT_ID"], 0),
                     "ALIAS": {al: s.get(al, {}).get("ac") for al in aliases},
                     "PASS": {al: (lambda x: {"passed": x["correct"], "scored": x["questions"]} if x else None)(
                                  ((es["concepts"].get(v["CONCEPT_ID"]) or {}).get("by_alias") or {}).get(al)) for al in aliases},
                     "EVAL_SET_QUESTIONS": (es["concepts"].get(v["CONCEPT_ID"]) or {}).get("questions", 0),
                     "COVERAGE_STATUS": ("UNCOVERED" if v.get("PROD_TRACES") and not (es["concepts"].get(v["CONCEPT_ID"]) or {}).get("questions")
                                         else v.get("COVERAGE_STATUS")),
                     "ALIAS_N": {al: s.get(al, {}).get("n") for al in aliases},
                     "JUDGE": {m: j.get(m.upper()) for m in jms}})
    if persona:
        # one persona: questions it asked in production, and its eval-set questions (QUESTION_TAGS) with their results
        thr = pass_threshold(a)
        tf2, tfp2 = alias_sql("tc.ALIAS", scope)
        asked = {r["CONCEPT_ID"]: r["N"] for r in qs(f"""SELECT tc.CONCEPT_ID, COUNT(DISTINCT tc.REQUEST_ID) AS N FROM {FW}.TRACE_CONCEPT tc
                    JOIN {FW}.TRACE_PERSONA p ON p.AGENT_ID = tc.AGENT_ID AND p.REQUEST_ID = tc.REQUEST_ID AND p.PERSONA_ID = %s
                    WHERE tc.AGENT_ID = %s AND tc.SOURCE = 'PROD'{tf2} GROUP BY 1""", (persona, a, *tfp2))}
        _, cur = current_eval_qids(a)
        mine = {t["QUESTION_ID"] for t in qs(f"SELECT QUESTION_ID FROM {FW}.QUESTION_TAGS WHERE AGENT_ID = %s AND PERSONA_ID = %s",
                                             (a, persona))} & cur
        by_c = {}
        for r in qs(f"""SELECT DISTINCT m.CONCEPT_ID, SPLIT_PART(m.SOURCE_ID, ':', -1) AS QID FROM {FW}.CONCEPT_MAP m
                        WHERE m.AGENT_ID = %s AND m.SOURCE = 'EVAL_ROW'""", (a,)):
            if r["QID"] in mine:
                by_c.setdefault(r["CONCEPT_ID"], set()).add(r["QID"])
        for x in rows:
            qids = by_c.get(x["CONCEPT_ID"], set())
            x["PROD_TRACES"] = asked.get(x["CONCEPT_ID"], 0)
            x["EVAL_SET_QUESTIONS"] = len(qids)
            x["COVERAGE_STATUS"] = "UNCOVERED" if x["PROD_TRACES"] and not qids else x.get("COVERAGE_STATUS")
            for al in aliases:
                sc = [es["question_results"].get(q_, {}).get(al) for q_ in qids]
                sc = [v for v in sc if v is not None]
                x["PASS"][al] = {"passed": sum(1 for v in sc if float(v) >= thr), "scored": len(sc)} if sc else None
    rows.sort(key=lambda x: (x["LAYER"], -(x["PROD_TRACES"] or 0)))
    return {"rows": rows, "aliases": aliases, "prod_alias": palias, "judge_metrics": jms, "persona": persona, "judge_labels": judge_labels(a), "frozen_judges": sorted(frozen),
            "versions": "all" if not scope else "prod", "pass_threshold": pass_threshold(a),
            "eval_set": es["current"], "runs": es["versions"], "not_run": es["not_run"], "other_runs": es["other_runs"]}


def register(app):
    router.register(app)
