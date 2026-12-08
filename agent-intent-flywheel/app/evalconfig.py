"""Flywheel judges as Cortex Agent Evaluation custom metrics, and how far to trust a judge's grades.

A judge prompt uses the evaluator's own placeholders ({{input}}, {{output}}, {{tool_info}}) plus flywheel-only context
blocks ({{instructions}}, {{sv_outline}}, ...). The evaluator cannot fill the flywheel blocks, so they are written in
for the agent version being evaluated (V_VERSION_CONTEXT). Promoted judges are pinned by version in the
`eval_custom_judges` setting and go into every eval run the flywheel starts; the app then skips judging them itself.

Confidence comes from the judge-vs-label pairs at the pass threshold: how often a pass / fail from the judge is right,
sensitivity and specificity, kappa, and a pass rate corrected for the judge's error rates, each with a bootstrap
95% interval. Kappa is agreement beyond chance, not a probability that a grade is right, so it is not used as one.
"""
import json
import random
import re

from fastapi import HTTPException
from pydantic import BaseModel

import settings

# flywheel-only placeholder -> column of V_VERSION_CONTEXT
CONTEXT_COLS = {"instructions": "INSTRUCTIONS", "tools": "TOOLS_BLOCK", "sv_outline": "SV_OUTLINE", "rules": "RULES_BLOCK",
                "out_of_scope": "OOS_BLOCK", "missing_fields": "MISSING_BLOCK"}
EVALUATOR_SLOTS = {"input", "output", "tool_info", "ground_truth"}
SCORE_RANGES = {"min_score": [0, 0.4], "median_score": [0.4, 0.7], "max_score": [0.7, 1]}
LONG_PROMPT = 12000


def metric_name(metric, version_no):
    return f"fw_{metric}_v{int(version_no)}"


def yq(s):
    """Double-quoted YAML scalar."""
    return json.dumps(str(s))


def block(s, indent):
    """YAML literal block body, indented."""
    pad = " " * indent
    return "\n".join(pad + line if line.strip() else "" for line in str(s).replace("\r", "").split("\n"))


def bootstrap(pairs, fn, n=1000, seed=7):
    """95% percentile interval of fn over resamples of pairs (None when fn is undefined on a resample)."""
    if len(pairs) < 2:
        return None
    rnd = random.Random(seed)
    vals = []
    for _ in range(n):
        v = fn([pairs[rnd.randrange(len(pairs))] for _ in pairs])
        if v is not None:
            vals.append(v)
    if len(vals) < n * 0.5:
        return None
    vals.sort()
    return [vals[int(0.025 * (len(vals) - 1))], vals[int(0.975 * (len(vals) - 1))]]


def confusion(pairs, thr):
    """pairs = [(label, judge)] -> counts at the pass threshold (label = truth)."""
    tp = sum(1 for x, y in pairs if x >= thr and y >= thr)
    fn = sum(1 for x, y in pairs if x >= thr and y < thr)
    fp = sum(1 for x, y in pairs if x < thr and y >= thr)
    tn = sum(1 for x, y in pairs if x < thr and y < thr)
    return tp, fn, fp, tn


def rates(pairs, thr):
    tp, fn, fp, tn = confusion(pairs, thr)
    div = lambda a, b: a / b if b else None  # noqa: E731
    return {"ppv": div(tp, tp + fp), "npv": div(tn, tn + fn), "sens": div(tp, tp + fn), "spec": div(tn, tn + fp),
            "agree": div(tp + tn, len(pairs))}


def corrected(observed, sens, spec):
    """Rogan-Gladen: true pass rate from the judged pass rate and the judge's sensitivity / specificity."""
    if observed is None or sens is None or spec is None or sens + spec - 1 <= 0.05:
        return None
    return min(1.0, max(0.0, (observed + spec - 1) / (sens + spec - 1)))


def register(app, x):
    FW, A, q, q1, qs, jv = x.FW, x.A, x.q, x.q1, x.qs, x.jv

    def setting(a, key, default=None):
        return settings.get_setting(qs, a, key, default, db=FW)

    def promoted(a):
        """Judge version ids promoted into the flywheel's eval runs (pinned)."""
        v = settings.get_setting(qs, a, "eval_custom_judges", db=FW, table="SETTINGS")
        return [s for s in (v or []) if isinstance(s, str)]

    def judge_rows(a, ids=None):
        rows = qs(f"""SELECT v.JUDGE_VERSION_ID, v.METRIC, v.VERSION_NO, v.MODEL, v.PROMPT, v.STATUS, v.CALIBRATION, m.APPLIES_TO
                      FROM {FW}.JUDGE_VERSIONS v JOIN {FW}.METRICS m ON m.AGENT_ID = v.AGENT_ID AND m.METRIC = v.METRIC
                      WHERE v.AGENT_ID = %s AND m.TIER = 'B' AND m.DELETED_AT IS NULL""", (a,))
        return [r for r in rows if ids is None or r["JUDGE_VERSION_ID"] in ids]

    def version_for(a, alias=None, version_name=None):
        if version_name:
            return version_name
        alias = (alias or x.prod_alias(a) or "").upper()
        r = q1(f"""SELECT VERSION_NAME FROM {FW}.AGENT_VERSIONS WHERE AGENT_ID = %s
                   AND VERSION_NAME IS NOT NULL
                   AND (ALIAS = %s OR ARRAY_CONTAINS(%s::VARIANT, ALIASES) OR (%s = 'DEFAULT' AND IS_DEFAULT))
                   ORDER BY CREATED_ON DESC LIMIT 1""", (a, alias, alias, alias))
        return (r or {}).get("VERSION_NAME")

    def render_metric(a, j, version_name):
        """One custom metric (YAML lines + notes) for judge version row j, with flywheel blocks filled for version_name."""
        ctx = q1(f"SELECT * FROM {FW}.V_VERSION_CONTEXT WHERE AGENT_ID = %s AND VERSION_NAME = %s", (a, version_name)) or {}
        prompt, notes = j["PROMPT"] or "", []
        for slot, col in CONTEXT_COLS.items():
            if "{{" + slot + "}}" in prompt:
                prompt = prompt.replace("{{" + slot + "}}", str(ctx.get(col) or "(none recorded)"))
        left = sorted(set(re.findall(r"\{\{([a-z_]+)\}\}", prompt)) - EVALUATOR_SLOTS)
        if left:
            raise HTTPException(400, f"{j['JUDGE_VERSION_ID']}: placeholders the evaluator cannot fill: {', '.join(left)}")
        if (j.get("APPLIES_TO") or "ALL") == "DATA":
            prompt += ("\n\nIf the trace shows no data tool call (no SQL or semantic view query), this metric does not apply: "
                       "return score 1 with a reason starting 'N/A:'.")
        prompt += ("\n\nReturn exactly one score from 0, 0.33, 0.67 or 1, using the anchors above, and a one or two sentence reason.")
        if len(prompt) > LONG_PROMPT:
            notes.append(f"prompt is {len(prompt):,} characters after filling context: confirm the first run scores it")
        lines = [f"  - name: {yq(metric_name(j['METRIC'], j['VERSION_NO']))}",
                 f"    model: {yq(j['MODEL'] or setting(a, 'judge_model', settings.DEFAULT_MODEL))}",
                 "    score_ranges:",
                 f"      min_score: {json.dumps(SCORE_RANGES['min_score'])}",
                 f"      median_score: {json.dumps(SCORE_RANGES['median_score'])}",
                 f"      max_score: {json.dumps(SCORE_RANGES['max_score'])}",
                 "    prompt: |",
                 block(prompt, 6)]
        return "\n".join(lines), notes

    def custom_metrics_yaml(a, version_name, ids=None):
        """YAML lines for the promoted (or given) judges, for START_EVAL; '' when none."""
        ids = promoted(a) if ids is None else ids
        if not ids or not version_name:
            return ""
        return "\n".join(render_metric(a, j, version_name)[0] for j in judge_rows(a, set(ids))) + "\n"

    def label_pairs(a, j):
        """[(label, judge score)] for one judge version: effective labels (human over reference) joined to its scores."""
        return [(float(r["L"]), float(r["J"])) for r in qs(f"""
            SELECT l.LABEL_SCORE AS L, s.SCORE AS J FROM {FW}.V_CAL_LABELS l
            JOIN {FW}.SCORES s ON s.AGENT_ID = l.AGENT_ID AND s.REQUEST_ID = l.REQUEST_ID AND s.JUDGE_VERSION_ID = %s
            WHERE l.AGENT_ID = %s AND l.METRIC = %s AND s.SCORE IS NOT NULL
            QUALIFY ROW_NUMBER() OVER (PARTITION BY l.REQUEST_ID ORDER BY s.SCORED_AT DESC NULLS LAST) = 1""",
            (j["JUDGE_VERSION_ID"], a, j["METRIC"])) if r["L"] is not None and r["J"] is not None]

    def confidence(a, j, thr, observed=None):
        """How far to trust this judge version, with bootstrap 95% intervals. observed = judged pass rate to correct."""
        pairs = label_pairs(a, j)
        n = len(pairs)
        out = {"judge_version_id": j["JUDGE_VERSION_ID"], "metric": j["METRIC"], "n": n, "threshold": thr,
               "labels_pass": sum(1 for x_, _ in pairs if x_ >= thr)}
        if n < 5:
            return {**out, "note": "fewer than 5 labelled traces: no estimate yet"}
        r = rates(pairs, thr)
        kap = lambda p: (x.agreement_stats(p) or {}).get("kappa")  # noqa: E731
        out.update({k: r[k] for k in ("ppv", "npv", "sens", "spec", "agree")})
        out["kappa"] = kap(pairs)
        for k in ("ppv", "npv", "sens", "spec", "agree"):
            out[f"{k}_ci"] = bootstrap(pairs, lambda p, k=k: rates(p, thr)[k])
        out["kappa_ci"] = bootstrap(pairs, kap)
        if observed is not None:
            out["observed"] = observed
            out["corrected"] = corrected(observed, r["sens"], r["spec"])
            out["corrected_ci"] = bootstrap(pairs, lambda p: corrected(observed, rates(p, thr)["sens"], rates(p, thr)["spec"]))
        if n < 30:
            out["note"] = f"based on {n} labelled traces: intervals are wide; label more to narrow them"
        return out

    def observed_rates(a, thr):
        """Judged pass rate per judge version on production traces (the rate a corrected estimate applies to)."""
        pa = x.prod_alias(a)
        return {r["JUDGE_VERSION_ID"]: (r["OK"] / r["N"] if r["N"] else None) for r in qs(f"""
            SELECT s.JUDGE_VERSION_ID, COUNT(*) AS N, COUNT_IF(s.SCORE >= %(t)s) AS OK FROM {FW}.SCORES s
            JOIN {FW}.TRACE_BASE b ON b.AGENT_ID = s.AGENT_ID AND b.REQUEST_ID = s.REQUEST_ID AND b.SOURCE = 'PROD' AND (%(p)s IS NULL OR b.ALIAS = %(p)s)
            WHERE s.AGENT_ID = %(a)s AND s.SCORE IS NOT NULL GROUP BY 1""", {"a": a, "t": thr, "p": None if x.trace_scope(a)["scope"] != "all" else pa})}

    # ------------------------------------------------------------------ API
    @app.get("/api/judges/confidence")
    def judges_confidence(agent: str = None):
        a = A(agent)
        thr = x.pass_threshold(a)
        obs = observed_rates(a, thr)
        act = {r["JUDGE_VERSION_ID"] for r in qs(f"SELECT JUDGE_VERSION_ID FROM {FW}.V_ACTIVE_JUDGES WHERE AGENT_ID = %s", (a,))}
        out = {j["METRIC"]: confidence(a, j, thr, obs.get(j["JUDGE_VERSION_ID"])) for j in judge_rows(a, act)}
        # the version eval runs are pinned to, when it is not the newest: shown next to it so the two can be compared
        pins = {p for p in promoted(a) if p not in act}
        for j in judge_rows(a, pins):
            if j["METRIC"] in out:
                out[j["METRIC"]]["pinned"] = confidence(a, j, thr, obs.get(j["JUDGE_VERSION_ID"]))
        return {"threshold": thr, "judges": out}

    @app.get("/api/eval-config")
    def eval_config(judges: str = "", alias: str = None, dataset_version: int = None, agent: str = None):
        """A complete Cortex Agent Evaluation config: dataset, agent version, built-in metrics and the chosen judges."""
        a = A(agent)
        thr = x.pass_threshold(a)
        alias = (alias or x.prod_alias(a) or "").upper()
        vname = version_for(a, alias)
        if not vname:
            raise HTTPException(400, f"alias {alias} not found in AGENT_VERSIONS")
        dq = f"SELECT DATASET_VERSION, DATASET_NAME FROM {FW}.DATASET_VERSIONS WHERE AGENT_ID = %s AND DATASET_NAME IS NOT NULL"
        ds = q1(dq + (" AND DATASET_VERSION = %s" if dataset_version else "") + " ORDER BY DATASET_VERSION DESC LIMIT 1",
                (a, dataset_version) if dataset_version else (a,))
        if not ds:
            raise HTTPException(400, "no registered eval-set version")
        ids = [s for s in judges.split(",") if s]
        rows = judge_rows(a, set(ids)) if ids else []
        obs = observed_rates(a, thr)
        head, body, warnings, included = [], [], [], []
        for j in sorted(rows, key=lambda r: r["METRIC"]):
            text, notes = render_metric(a, j, vname)
            cf = confidence(a, j, thr, obs.get(j["JUDGE_VERSION_ID"]))
            cal = jv(j["CALIBRATION"]) or {}
            status = "frozen (calibrated)" if j["STATUS"] == "FROZEN" else "candidate, not calibrated"
            agree = (f"kappa {cf['kappa']:.2f} on {cf['n']} labels" if cf.get("kappa") is not None
                     else f"{cf['n']} labels" if cf["n"] else "no labels")
            head.append(f"#   {metric_name(j['METRIC'], j['VERSION_NO'])}: {j['METRIC']} v{j['VERSION_NO']}, {status}, {agree}")
            if j["STATUS"] != "FROZEN":
                warnings.append(f"{j['METRIC']} v{j['VERSION_NO']} is a candidate: not calibrated against labels yet")
            warnings += [f"{j['METRIC']} v{j['VERSION_NO']}: {n_}" for n_ in notes]
            body.append(text)
            included.append({"judge_version_id": j["JUDGE_VERSION_ID"], "metric": j["METRIC"], "version": j["VERSION_NO"],
                             "name": metric_name(j["METRIC"], j["VERSION_NO"]), "status": j["STATUS"], "confidence": cf,
                             "kappa_last_calibration": cal.get("kappa")})
        builtins = setting(a, "eval_metrics", ["answer_correctness", "logical_consistency"])
        yaml = "\n".join([
            f"# Cortex Agent Evaluation config exported from the Agent Flywheel",
            f"# agent {a} version {alias} ({vname}), eval set v{ds['DATASET_VERSION']} ({ds['DATASET_NAME']})",
            f"# pass threshold used by the flywheel: {thr}",
            *(["# flywheel judges (custom metrics):"] + head if head else ["# no flywheel judges included"]),
            *[f"# WARNING: {w}" for w in warnings],
            "evaluation:",
            "  agent_params:",
            f"    agent_name: {yq(a)}",
            '    agent_type: "CORTEX AGENT"',
            f"    agent_version: {yq(alias)}",
            "  run_params:",
            f"    label: {yq(f'flywheel export {alias} d{ds['DATASET_VERSION']}')}",
            '    description: "exported from the Agent Flywheel"',
            "  source_metadata:",
            '    type: "dataset"',
            f"    dataset_name: {yq(ds['DATASET_NAME'])}",
            "metrics:",
            *[f"  - name: {yq(m)}" for m in builtins],
            *body,
        ]) + "\n"
        return {"yaml": yaml, "alias": alias, "version_name": vname, "dataset_version": ds["DATASET_VERSION"],
                "judges": included, "warnings": warnings, "promoted": promoted(a)}

    @app.get("/api/eval-metrics")
    def eval_metrics(agent: str = None):
        """Built-in Cortex metrics every flywheel eval run scores, and the flywheel judges promoted into them."""
        a = A(agent)
        on = setting(a, "eval_metrics", ["answer_correctness", "logical_consistency"])
        return {"builtins": [{"metric": m, "label": l, "needs": n, "ground_truth": gt, "on": m in on} for m, (l, n, gt) in x.BUILTINS.items()],
                "promoted": promoted(a)}

    class Builtins(BaseModel):
        metrics: list[str]

    @app.post("/api/eval-metrics")
    def eval_metrics_set(b: Builtins, agent: str = None):
        a = A(agent)
        bad = [m for m in b.metrics if m not in x.BUILTINS]
        if bad:
            raise HTTPException(400, f"unknown built-in metrics: {', '.join(bad)}")
        if not b.metrics:
            raise HTTPException(400, "keep at least one built-in metric")
        settings.set_setting(q, a, "eval_metrics", b.metrics, "Built-in metrics scored in every flywheel eval run", db=FW)
        return {"metrics": b.metrics}

    class Promote(BaseModel):
        judge_version_id: str
        on: bool = True

    @app.post("/api/judges/promote")
    def judges_promote(b: Promote, agent: str = None):
        """Add / remove a judge version from every eval run the flywheel starts (one pinned version per metric)."""
        a = A(agent)
        j = next(iter(judge_rows(a, {b.judge_version_id})), None)
        if not j:
            raise HTTPException(404, "judge version not found")
        if b.on:
            render_metric(a, j, version_for(a))  # fails early if the prompt cannot be exported
        cur = [s for s in promoted(a) if not s.startswith(f"{j['METRIC']}@")]
        if b.on:
            cur.append(b.judge_version_id)
        settings.set_setting(q, a, "eval_custom_judges", cur, "Judge versions scored inside every flywheel eval run (custom metrics)", db=FW)
        job = backfill_production(a, b.judge_version_id) if b.on else None
        return {"promoted": cur, "backfill_job_id": job and job["job_id"]}

    def backfill_production(a, vid):
        """Score every production trace this judge version has not scored yet, so production pages and the corrected
        pass rate use the promoted version everywhere, not just inside new eval runs. Chunks of 50 keep each CALL short."""
        def work(job):
            ids = [r["REQUEST_ID"] for r in qs(f"""SELECT b.REQUEST_ID FROM {FW}.TRACE_BASE b
                        WHERE b.AGENT_ID = %s AND b.SOURCE = 'PROD' AND NOT EXISTS (SELECT 1 FROM {FW}.SCORES s
                              WHERE s.AGENT_ID = b.AGENT_ID AND s.REQUEST_ID = b.REQUEST_ID AND s.JUDGE_VERSION_ID = %s)
                        ORDER BY b.START_TS DESC""", (a, vid))]
            job["log"].append(f"{len(ids)} production traces to score with {vid}")
            done = 0
            for i in range(0, len(ids), 50):
                chunk = ids[i:i + 50]
                r = q1(f"CALL {FW}.SCORE_TRACES(%s, %s, PARSE_JSON(%s), NULL, PARSE_JSON(%s))",
                       (a, len(chunk), json.dumps(chunk), json.dumps([vid])))
                done += int((x.jv(list(r.values())[0]) or {}).get("total") or 0)
                job["log"].append(f"scored {done} of {len(ids)}")
            return {"judge_version_id": vid, "traces": len(ids), "scored": done}
        return x.background("judge_backfill", work, agent=a, judge_version_id=vid)

    return {"custom_metrics_yaml": custom_metrics_yaml, "promoted": promoted, "version_for": version_for,
            "metric_name": metric_name, "backfill_production": backfill_production}
