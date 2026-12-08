"""Judges: live rubric editor, prompt optimization (AI Function Studio) and per-trace calibration."""
import json
import re
from datetime import datetime

from fastapi import HTTPException
from pydantic import BaseModel

import settings
import sim
from common import Routes, A, FW, background, conn, jv, q, q1, qs, setting, trace_scope
from routes.evalset import EVALCFG, JUDGE_METRICS, judge_labels, judge_metrics
from routes.traces import trace

router = Routes()


# ------------------------------------------------------------------ judges (live rubric editor)
# A rubric is the structured form of a reference-free judge: what it checks, an anchor per band, and which context
# blocks the judge sees. Every save is a new CANDIDATE version in JUDGE_VERSIONS (never an edit in place);
# PROMPT is rendered from the rubric, so SCORE_TRACES / CALIBRATE need nothing new.
BANDS = [0, 0.33, 0.67, 1]
CONTEXT_BLOCKS = [  # key, heading in the prompt, placeholder filled by SCORE_TRACES
    ("instructions", "Agent instructions (the behavior the owner asked for)", "{{instructions}}"),
    ("tools", "Available tools and when to use them", "{{tools}}"),
    ("sv_outline", "Semantic model the agent can query", "{{sv_outline}}"),
    ("rules", "Business definitions", "{{rules}}"),
    ("out_of_scope", "Out of scope topics", "{{out_of_scope}}"),
    ("missing_fields", "Intents the data does NOT model (no governed path)", "{{missing_fields}}"),
    ("persona", "Who asked (their persona card: success signal, data literacy, stakes)", "{{persona}}"),
    ("tool_info", "Full agent trace (plan, tool calls, generated SQL, tool results)", "{{tool_info}}"),
]


METRIC_RE = re.compile(r"^[a-z][a-z0-9_]{2,40}$")
# Built-in Cortex Agent eval metrics a reference-free judge can be calibrated against (their scores on eval runs
# become TIER_A labels, SEED_CAL_LABELS). The first three compare with the eval set's ground truth.
BUILTINS = {"answer_correctness": ("answer correctness", "the expected answer", True),
            "tool_selection_accuracy": ("tool selection", "the expected tools", True),
            "tool_execution_accuracy": ("tool execution", "the expected tool calls", True),
            "logical_consistency": ("logical consistency", "no ground truth (built-in, reference-free)", False)}


def builtin_counts(a):
    return {r["METRIC_NAME"]: r["N"] for r in qs(f"""SELECT METRIC_NAME, COUNT(DISTINCT REQUEST_ID) AS N FROM {FW}.V_EVAL_SCORES
                WHERE AGENT_ID = %s AND SCORE IS NOT NULL GROUP BY 1""", (a,)) if r["METRIC_NAME"] in BUILTINS}


def render_rubric(r):
    """Judge prompt from a rubric: {intent, context[], criteria[], anchors{"1","0.67","0.33","0"}, notes}."""
    ctx = set(r.get("context") or [])
    parts = [(r.get("intent") or "You grade a data agent's answer WITHOUT a reference answer.").strip()]
    for k, head, ph in CONTEXT_BLOCKS:
        if k in ctx and k != "tool_info":
            parts.append(f"{head}:\n{ph}")
    qa = "User question: {{input}}"
    if "tool_info" in ctx:
        qa += "\n" + CONTEXT_BLOCKS[-1][1] + ":\n{{tool_info}}"
    parts.append(qa + "\nAgent answer: {{output}}")
    crit = [c.strip() for c in (r.get("criteria") or []) if c and c.strip()]
    if crit:
        parts.append("Judge:\n" + "\n".join(f"{i + 1}. {c}" for i, c in enumerate(crit)))
    an = r.get("anchors") or {}
    parts.append("Score anchors:\n" + "\n".join(f"- {b} = {(an.get(str(b)) or '').strip()}" for b in ("1", "0.67", "0.33", "0")))
    if (r.get("notes") or "").strip():
        parts.append(r["notes"].strip())
    return "\n\n".join(parts)


SEPARATOR = re.compile(r"^[\W_]{3,}$")                       # ═════, -----, ****
HEADING = re.compile(r"^[A-Z][A-Z0-9 /&()'-]{2,60}:?$")      # SCORING TRIGGERS, CRITICAL RULES:
BULLET = re.compile(r"^(?:[-*•]|\d+[.)])\s+")


def parse_prompt(prompt, context_spec):
    """Best-effort rubric from a prompt written before the editor existed, so seeded judges open in the form.
    Context headings and {{placeholder}} lines are implied by the context blocks; other lines before the anchors are
    checks (a line that wraps onto the next is one check), lines after them are notes. fits_form = False when the
    prompt has structure the form cannot hold (sections, separators, long rule lists): it should open as a prompt."""
    lines = [ln.strip() for ln in (prompt or "").splitlines()]
    intent = lines[0] if lines and "{{" not in lines[0] and not lines[0].endswith(":") else ""
    crit, anchors, notes, after, structure = [], {}, [], False, 0
    prev_open = False   # last check ended mid-sentence, so a lowercase line continues it
    for t in lines[1:] if intent else lines:
        if t.startswith("Score anchors"):
            after, prev_open = True, False
            continue
        if not t:
            prev_open = False
            continue
        if SEPARATOR.match(t) or (HEADING.match(t) and not t.startswith("-")):
            structure += 1
            prev_open = False
            continue
        if "{{" in t or t.endswith(":") or re.match(r"^(Judge|Check)\s*:?$", t):
            prev_open = False
            continue
        m = re.match(r"^-\s*([01](?:\.\d+)?)\s*=\s*(.*)$", t)
        if after and m:
            v = min(BANDS, key=lambda x: abs(x - float(m.group(1))))
            anchors.setdefault(str(v), m.group(2))
            continue
        bullet = bool(BULLET.match(t))
        text = BULLET.sub("", t)
        target = notes if after else crit
        if target and prev_open and not bullet and text[:1].islower():
            target[-1] = f"{target[-1]} {text}"
        else:
            target.append(text)
        prev_open = not re.search(r"[.!?)\]]$", text)
    ctx = context_spec if isinstance(context_spec, list) else json.loads(context_spec or "[]")
    fits = structure == 0 and len(crit) <= 12 and len(prompt or "") <= 4000
    return {"intent": intent, "context": ctx, "criteria": crit, "anchors": anchors, "notes": "\n".join(notes), "parsed": True,
            "fits_form": fits}


@router.get("/api/judges")
def judges(agent: str = None):
    a = A(agent)
    allm = qs(f"SELECT METRIC, DESCRIPTION, APPLIES_TO, CALIBRATES_TO, ENABLED, DELETED_AT FROM {FW}.METRICS "
              f"WHERE AGENT_ID = %s AND TIER = 'B'", (a,))
    metrics = [m for m in allm if not m["DELETED_AT"]]
    versions = qs(f"""SELECT JUDGE_VERSION_ID, METRIC, VERSION_NO, MODEL, PROMPT, CONTEXT_SPEC, RUBRIC, STATUS, CALIBRATION,
                             PARENT_VERSION, NOTE, CREATED_AT, FROZEN_AT FROM {FW}.JUDGE_VERSIONS
                      WHERE AGENT_ID = %s ORDER BY METRIC, VERSION_NO DESC""", (a,))
    scored = {r["JUDGE_VERSION_ID"]: r for r in qs(f"""SELECT JUDGE_VERSION_ID, COUNT(*) AS N, AVG(SCORE) AS MEAN,
                    COUNT_IF(SCORE < 0.5) AS N_LOW FROM {FW}.SCORES WHERE AGENT_ID = %s GROUP BY 1""", (a,))}
    labels = {r["METRIC"]: r for r in qs(f"""SELECT METRIC, COUNT_IF(LABEL_SOURCE = 'HUMAN') AS HUMAN, COUNT_IF(LABEL_SOURCE = 'TIER_A') AS TIER_A,
                    COUNT_IF(SPLIT = 'HOLDOUT') AS HOLDOUT FROM {FW}.V_CAL_LABELS WHERE AGENT_ID = %s GROUP BY 1""", (a,))}
    lab = judge_labels(a)
    order = judge_metrics(a)
    out = []
    for m in sorted(metrics, key=lambda x: (x["METRIC"] not in order, order.index(x["METRIC"]) if x["METRIC"] in order else 0, x["METRIC"])):
        vs = [v for v in versions if v["METRIC"] == m["METRIC"]]
        for v in vs:
            v["RUBRIC"] = jv(v["RUBRIC"]); v["CALIBRATION"] = jv(v["CALIBRATION"]); v["CONTEXT_SPEC"] = jv(v["CONTEXT_SPEC"])
            v["SCORED"] = scored.get(v["JUDGE_VERSION_ID"], {}).get("N", 0)
            v["MEAN"] = scored.get(v["JUDGE_VERSION_ID"], {}).get("MEAN")
            v["N_LOW"] = scored.get(v["JUDGE_VERSION_ID"], {}).get("N_LOW", 0)
        active = next((v for v in vs if v["STATUS"] != "RETIRED"), None)
        out.append({**m, "LABEL": lab.get(m["METRIC"]), "SEEDED": m["METRIC"] in JUDGE_METRICS, "ACTIVE": active, "VERSIONS": vs,
                    "RUBRIC": (active or {}).get("RUBRIC") or (parse_prompt(active["PROMPT"], active["CONTEXT_SPEC"]) if active else None),
                    "LABELS": labels.get(m["METRIC"], {"HUMAN": 0, "TIER_A": 0, "HOLDOUT": 0})})
    bc = builtin_counts(a)
    for j in out:
        j["GROUND_TRUTH_TRACES"] = bc.get(j["CALIBRATES_TO"] or "", 0)
    gate = settings.get_settings(qs, a, ["freeze_kappa", "freeze_band_agreement", "min_cal_labels", "judge_model"], db=FW)
    deleted = [{"metric": m["METRIC"], "label": lab.get(m["METRIC"], m["METRIC"]), "deleted_at": m["DELETED_AT"],
                "scores": sum(v.get("N", 0) for k, v in scored.items() if k.startswith(f"{m['METRIC']}@")),
                "labels": sum((labels.get(m["METRIC"]) or {}).get(k, 0) for k in ("HUMAN", "TIER_A")),
                "seeded": m["METRIC"] in JUDGE_METRICS} for m in allm if m["DELETED_AT"]]
    return {"judges": out, "deleted": deleted, "bands": BANDS, "context_blocks": [{"key": k, "label": h, "placeholder": p} for k, h, p in CONTEXT_BLOCKS],
            "gate": gate, "builtins": [{"metric": m, "label": l, "compares_with": w, "ground_truth": gt, "traces": bc.get(m, 0)}
                                       for m, (l, w, gt) in BUILTINS.items()]}


class Rubric(BaseModel):
    metric: str | None = None
    label: str | None = None
    description: str | None = None
    applies_to: str = "ALL"
    intent: str | None = None
    context: list[str] = []
    criteria: list[str] = []
    anchors: dict = {}
    notes: str | None = None
    prompt: str | None = None   # raw-prompt mode: used as is instead of rendering the rubric
    note: str | None = None     # version note
    calibrates_to: str | None = None   # built-in metric whose eval scores calibrate this judge; "" = human labels only


def rubric_prompt(b: Rubric):
    rub = {"label": b.label, "intent": b.intent, "context": b.context, "criteria": b.criteria, "anchors": b.anchors, "notes": b.notes}
    prompt = b.prompt if (b.prompt or "").strip() else render_rubric(rub)
    if "{{output}}" not in prompt and "{{tool_info}}" not in prompt:
        raise HTTPException(400, "the judge must see the answer ({{output}}) or the trace ({{tool_info}})")
    ctx = [k for k, _, ph in CONTEXT_BLOCKS if ph in prompt]
    return prompt, ctx, (None if (b.prompt or "").strip() else rub)


def set_calibrates_to(a, metric, gt):
    """Change which built-in metric calibrates the judge; TIER_A labels from the previous mapping are dropped."""
    if gt is None:
        return
    gt = gt or None
    if gt and gt not in BUILTINS:
        raise HTTPException(400, f"calibrates_to must be one of {', '.join(BUILTINS)} or empty")
    cur = q1(f"SELECT CALIBRATES_TO AS C FROM {FW}.METRICS WHERE AGENT_ID = %s AND METRIC = %s", (a, metric)).get("C")
    if cur != gt:
        q(f"UPDATE {FW}.METRICS SET CALIBRATES_TO = %s WHERE AGENT_ID = %s AND METRIC = %s", (gt, a, metric))
        q(f"DELETE FROM {FW}.CAL_LABELS WHERE AGENT_ID = %s AND METRIC = %s AND LABEL_SOURCE = 'TIER_A'", (a, metric))


def save_version(a, metric, prompt, ctx, rub, note):
    cur = q1(f"SELECT COALESCE(MAX(VERSION_NO), 0) AS N, MAX_BY(JUDGE_VERSION_ID, VERSION_NO) AS P FROM {FW}.JUDGE_VERSIONS "
             f"WHERE AGENT_ID = %s AND METRIC = %s", (a, metric))
    model = setting(a, "judge_model") or settings.DEFAULT_MODEL
    n = int(cur.get("N") or 0) + 1
    vid = f"{metric}@v{n}"
    q(f"""INSERT INTO {FW}.JUDGE_VERSIONS (AGENT_ID, JUDGE_VERSION_ID, METRIC, VERSION_NO, MODEL, PROMPT, CONTEXT_SPEC, RUBRIC,
                                                STATUS, PARENT_VERSION, NOTE)
          SELECT %s, %s, %s, %s, %s, %s, PARSE_JSON(%s), PARSE_JSON(%s), 'CANDIDATE', %s, %s""",
      (a, vid, metric, n, model, prompt, json.dumps(ctx), json.dumps(rub) if rub else None, cur.get("P"), note or "edited in the app"))
    # the newest non-retired version is the one production pages read, so score production with it straight away
    if trace_scope(a)["scope"] == "all" and q1(
            f"SELECT 1 AS X FROM {FW}.V_ACTIVE_JUDGES WHERE AGENT_ID = %s AND JUDGE_VERSION_ID = %s AND TIER = 'B'", (a, vid)):
        try:
            EVALCFG["backfill_production"](a, vid)
        except Exception as e:   # scoring is best effort; the version is saved either way
            print(f"backfill {vid}: {e}", flush=True)
    return vid


@router.get("/api/judges/library")
def judge_library(agent: str = None):
    """Built-in judge templates this agent does not have yet (new agents get only setting default_judges)."""
    a = A(agent)
    return {"templates": qs(f"""SELECT t.METRIC FROM {FW}.JUDGE_TEMPLATES t
                               WHERE NOT EXISTS (SELECT 1 FROM {FW}.METRICS m WHERE m.AGENT_ID = %s AND m.METRIC = t.METRIC)
                               ORDER BY 1""", (a,))}


class LibraryAdd(BaseModel):
    metric: str


@router.post("/api/judges/library")
def judge_library_add(b: LibraryAdd, agent: str = None):
    """Add a template judge: append it to the agent's default_judges and re-run SEED_JUDGES (adds only what is missing)."""
    a = A(agent)
    if not q1(f"SELECT 1 AS X FROM {FW}.JUDGE_TEMPLATES WHERE METRIC = %s", (b.metric,)):
        raise HTTPException(404, "no such judge template")
    cur = setting(a, "default_judges") or []
    settings.set_setting(q, a, "default_judges", sorted(set(cur) | {b.metric}), "Judges for this agent", db=FW)
    q(f"CALL {FW}.SEED_JUDGES(%s)", (a,))
    return {"added": b.metric}


@router.post("/api/judges")
def judge_create(b: Rubric, agent: str = None):
    a = A(agent)
    m = (b.metric or "").strip().lower()
    if not METRIC_RE.match(m):
        raise HTTPException(400, "judge name: lowercase letters, digits and _, 3-41 characters, starting with a letter")
    if q1(f"SELECT 1 AS X FROM {FW}.METRICS WHERE AGENT_ID = %s AND METRIC = %s", (a, m)):
        raise HTTPException(409, f"{m} already exists; save a new version instead")
    if b.applies_to not in ("ALL", "DATA"):
        raise HTTPException(400, "applies_to must be ALL or DATA")
    prompt, ctx, rub = rubric_prompt(b)
    q(f"""INSERT INTO {FW}.METRICS (AGENT_ID, METRIC, TIER, DESCRIPTION, APPLIES_TO, BANDS, ENABLED)
          SELECT %s, %s, 'B', %s, %s, PARSE_JSON(%s), TRUE""", (a, m, b.description, b.applies_to, json.dumps(BANDS)))
    set_calibrates_to(a, m, b.calibrates_to)
    return {"judge_version_id": save_version(a, m, prompt, ctx, rub, b.note or "created in the app")}


@router.post("/api/judges/{metric}/versions")
def judge_save(metric: str, b: Rubric, agent: str = None):
    a = A(agent)
    if not q1(f"SELECT 1 AS X FROM {FW}.METRICS WHERE AGENT_ID = %s AND METRIC = %s AND TIER = 'B'", (a, metric)):
        raise HTTPException(404, f"no reference-free judge {metric}")
    prompt, ctx, rub = rubric_prompt(b)
    if b.description is not None or b.applies_to:
        q(f"UPDATE {FW}.METRICS SET DESCRIPTION = COALESCE(%s, DESCRIPTION), APPLIES_TO = %s WHERE AGENT_ID = %s AND METRIC = %s",
          (b.description, b.applies_to if b.applies_to in ("ALL", "DATA") else "ALL", a, metric))
    set_calibrates_to(a, metric, b.calibrates_to)
    return {"judge_version_id": save_version(a, metric, prompt, ctx, rub, b.note)}


@router.post("/api/judges/render")
def judge_render(b: Rubric):
    prompt, ctx, _ = rubric_prompt(b)
    return {"prompt": prompt, "context": ctx}


class Preview(BaseModel):
    rubric: Rubric
    metric: str | None = None          # compare with this judge's saved scores and human labels
    request_ids: list[str] = []
    n: int = 5
    source: str = "PROD"


@router.get("/api/judges/sample")
def judge_sample(agent: str = None, n: int = 5, source: str = "PROD", data_only: bool = False, metric: str = None,
                 gt: str = None, seed: int = 0):
    """Traces to try a draft on. PROD / EVAL: recent ones, the saved judge's lowest scores first when a metric is given.
    GT: eval answers that have a ground-truth score from built-in metric `gt`, spread across its bands."""
    a = A(agent)
    n = max(1, min(int(n), 20))
    if source.upper() == "GT":
        if gt not in BUILTINS:
            raise HTTPException(400, "pick the built-in metric to compare with")
        return qs(f"""SELECT * FROM (
                        SELECT e.REQUEST_ID, LEFT(t.QUESTION, 300) AS QUESTION, t.ALIAS, t.START_TS, e.SCORE AS GT_SCORE
                        FROM {FW}.V_EVAL_SCORES e JOIN {FW}.V_TRACES t ON t.AGENT_ID = e.AGENT_ID AND t.REQUEST_ID = e.REQUEST_ID
                        WHERE e.AGENT_ID = %s AND e.METRIC_NAME = %s AND e.SCORE IS NOT NULL AND t.ANSWER IS NOT NULL
                        QUALIFY ROW_NUMBER() OVER (PARTITION BY e.REQUEST_ID ORDER BY e.TS DESC) = 1)
                      QUALIFY ROW_NUMBER() OVER (PARTITION BY ROUND(GT_SCORE * 3) ORDER BY HASH(REQUEST_ID, %s)) <= CEIL(%s / 4)
                      ORDER BY GT_SCORE, REQUEST_ID LIMIT %s""", (a, gt, int(seed), n, n))
    src = "PROD" if source.upper() == "PROD" else "EVAL"
    order = "t.START_TS DESC"
    join = ""
    params = [a, src]
    if metric:
        join = (f" LEFT JOIN {FW}.SCORES s ON s.AGENT_ID = t.AGENT_ID AND s.REQUEST_ID = t.REQUEST_ID AND s.JUDGE_VERSION_ID = "
                f"(SELECT JUDGE_VERSION_ID FROM {FW}.V_ACTIVE_JUDGES WHERE AGENT_ID = %s AND METRIC = %s)")
        params = [a, metric, a, src]
        order = "s.SCORE NULLS LAST, t.START_TS DESC"
    dw = f" AND EXISTS (SELECT 1 FROM {FW}.V_TRACE_TOOL_INFO ti WHERE ti.AGENT_ID = t.AGENT_ID AND ti.REQUEST_ID = t.REQUEST_ID AND ti.N_TOOL_STEPS > 0)" if data_only else ""
    return qs(f"""SELECT t.REQUEST_ID, LEFT(t.QUESTION, 300) AS QUESTION, t.ALIAS, t.START_TS FROM {FW}.V_TRACES t{join}
                  WHERE t.AGENT_ID = %s AND t.SOURCE = %s AND t.QUESTION IS NOT NULL AND t.ANSWER IS NOT NULL{dw}
                  ORDER BY {order} LIMIT %s""", (*params, n))


@router.post("/api/judges/preview")
def judge_preview(b: Preview, agent: str = None):
    """Score the draft on a few traces with PREVIEW_JUDGE (writes nothing), next to the saved judge and human labels."""
    a = A(agent)
    prompt, _, _ = rubric_prompt(b.rubric)
    ids = b.request_ids[:20] or [r["REQUEST_ID"] for r in judge_sample(a, b.n, b.source, b.rubric.applies_to == "DATA", b.metric)]
    if not ids:
        return {"results": [], "prompt_example": None}
    r = q(f"CALL {FW}.PREVIEW_JUDGE(%s, %s, PARSE_JSON(%s))", (a, prompt, json.dumps(ids)))
    res = jv(list(r[0].values())[0]) or {}
    meta = {x["REQUEST_ID"]: x for x in qs(f"""SELECT REQUEST_ID, LEFT(QUESTION, 300) AS QUESTION, ALIAS, SOURCE FROM {FW}.V_TRACES
                                              WHERE AGENT_ID = %s AND REQUEST_ID IN (SELECT VALUE::STRING FROM TABLE(FLATTEN(PARSE_JSON(%s))))""",
                                           (a, json.dumps(ids)))}
    saved, human = {}, {}
    if b.metric:
        saved = {x["REQUEST_ID"]: x for x in qs(f"""SELECT s.REQUEST_ID, s.SCORE, s.REASON, s.JUDGE_VERSION_ID FROM {FW}.SCORES s
                    JOIN {FW}.V_ACTIVE_JUDGES j ON j.AGENT_ID = s.AGENT_ID AND j.JUDGE_VERSION_ID = s.JUDGE_VERSION_ID
                    WHERE s.AGENT_ID = %s AND s.METRIC = %s""", (a, b.metric))}
        human = {x["REQUEST_ID"]: x for x in qs(f"""SELECT REQUEST_ID, LABEL_SCORE, NOTE FROM {FW}.CAL_LABELS
                    WHERE AGENT_ID = %s AND METRIC = %s AND LABEL_SOURCE = 'HUMAN'""", (a, b.metric))}
    gtm = b.rubric.calibrates_to if b.rubric.calibrates_to is not None else (
        q1(f"SELECT CALIBRATES_TO AS C FROM {FW}.METRICS WHERE AGENT_ID = %s AND METRIC = %s", (a, b.metric)).get("C") if b.metric else None)
    gtr = {}
    if gtm:
        gtr = {x["REQUEST_ID"]: x for x in qs(f"""SELECT REQUEST_ID, SCORE, LEFT(EXPLANATION, 800) AS EXPLANATION FROM {FW}.V_EVAL_SCORES
                    WHERE AGENT_ID = %s AND METRIC_NAME = %s AND SCORE IS NOT NULL
                      AND REQUEST_ID IN (SELECT VALUE::STRING FROM TABLE(FLATTEN(PARSE_JSON(%s))))
                    QUALIFY ROW_NUMBER() OVER (PARTITION BY REQUEST_ID ORDER BY TS DESC) = 1""", (a, gtm, json.dumps(ids)))}
    snap = lambda v: None if v is None else min(BANDS, key=lambda x: abs(x - float(v)))  # noqa: E731
    rows = [{**x, **{k: meta.get(x["request_id"], {}).get(k) for k in ("QUESTION", "ALIAS", "SOURCE")},
             "saved": saved.get(x["request_id"]), "human": human.get(x["request_id"]),
             "ground_truth": ({"score": snap(gtr[x["request_id"]]["SCORE"]), "raw": gtr[x["request_id"]]["SCORE"],
                               "explanation": gtr[x["request_id"]]["EXPLANATION"], "metric": gtm} if x["request_id"] in gtr else None)}
            for x in res.get("results", [])]
    return {"results": rows, "prompt_example": res.get("prompt_example"), "model": res.get("model")}


class ScoreReq(BaseModel):
    max_traces: int = 50


@router.post("/api/judges/{metric}/score")
def judge_score(metric: str, b: ScoreReq, agent: str = None):
    """Score the newest traces the active version of this judge has not scored yet (SCORE_TRACES)."""
    a = A(agent)
    r = q(f"CALL {FW}.SCORE_TRACES(%s, %s, NULL, PARSE_JSON(%s))", (a, max(1, min(b.max_traces, 200)), json.dumps([metric])))
    return {"result": jv(list(r[0].values())[0])}


class CalibrateReq(BaseModel):
    max_traces: int = 60     # eval answers with ground truth the active version scores first (AI cost cap)


@router.post("/api/judges/{metric}/calibrate")
def judge_calibrate(metric: str, b: CalibrateReq, agent: str = None):
    """Background job: score up to max_traces ground-truth-labeled eval answers (held-out first, spread across bands) and
    the human-labeled traces with the active version, then CALIBRATE compares the judge with both label sources."""
    a = A(agent)
    act = q1(f"SELECT JUDGE_VERSION_ID AS V FROM {FW}.V_ACTIVE_JUDGES WHERE AGENT_ID = %s AND METRIC = %s AND TIER = 'B'", (a, metric)).get("V")
    if not act:
        raise HTTPException(404, f"no active version of {metric}")
    cap = max(0, min(int(b.max_traces), 300))

    def work(job):
        q(f"CALL {FW}.SEED_CAL_LABELS(%s)", (a,))
        ids = [r["REQUEST_ID"] for r in qs(f"""SELECT REQUEST_ID FROM (
                    SELECT l.REQUEST_ID, l.LABEL_SOURCE, l.SPLIT,
                           ROW_NUMBER() OVER (PARTITION BY l.LABEL_SOURCE, l.SPLIT, l.LABEL_SCORE ORDER BY HASH(l.REQUEST_ID)) AS RN
                    FROM {FW}.V_CAL_LABELS l
                    WHERE l.AGENT_ID = %s AND l.METRIC = %s AND NOT EXISTS (SELECT 1 FROM {FW}.SCORES s WHERE s.AGENT_ID = l.AGENT_ID
                          AND s.REQUEST_ID = l.REQUEST_ID AND s.JUDGE_VERSION_ID = %s))
                  ORDER BY LABEL_SOURCE = 'HUMAN' DESC, SPLIT = 'HOLDOUT' DESC, RN LIMIT %s""", (a, metric, act, cap))]
        job["log"].append(f"{len(ids)} labeled traces to score with {act}")
        done = 0
        for i in range(0, len(ids), 25):
            chunk = ids[i:i + 25]
            q(f"CALL {FW}.SCORE_TRACES(%s, %s, PARSE_JSON(%s), PARSE_JSON(%s))", (a, len(chunk), json.dumps(chunk), json.dumps([metric])))
            done += len(chunk)
            job["progress"] = {"scored": done, "of": len(ids)}
            job["log"].append(f"scored {done} of {len(ids)}")
        r = q(f"CALL {FW}.CALIBRATE(%s, %s, FALSE)", (a, metric))
        return (jv(list(r[0].values())[0]) or {}).get(act)

    return background("calibrate", work, metric=metric, judge_version_id=act)


class JudgeStatus(BaseModel):
    judge_version_id: str | None = None
    status: str | None = None          # RETIRED | CANDIDATE (restore)
    enabled: bool | None = None


@router.post("/api/judges/{metric}/status")
def judge_status(metric: str, b: JudgeStatus, agent: str = None):
    a = A(agent)
    if b.enabled is not None:
        q(f"UPDATE {FW}.METRICS SET ENABLED = %s WHERE AGENT_ID = %s AND METRIC = %s", (b.enabled, a, metric))
    if b.status:
        if b.status not in ("RETIRED", "CANDIDATE") or not b.judge_version_id:
            raise HTTPException(400, "status must be RETIRED or CANDIDATE, with judge_version_id")
        q(f"UPDATE {FW}.JUDGE_VERSIONS SET STATUS = %s WHERE AGENT_ID = %s AND METRIC = %s AND JUDGE_VERSION_ID = %s AND STATUS <> 'FROZEN'",
          (b.status, a, metric, b.judge_version_id))
    return {"ok": True}


def judge_history(a, metric):
    n_scores = (q1(f"SELECT COUNT(*) AS N FROM {FW}.SCORES WHERE AGENT_ID = %s AND METRIC = %s", (a, metric)) or {}).get("N", 0)
    n_labels = (q1(f"SELECT COUNT(*) AS N FROM {FW}.CAL_LABELS WHERE AGENT_ID = %s AND METRIC = %s", (a, metric)) or {}).get("N", 0)
    return n_scores, n_labels


def unpromote(a, metric):
    """Drop the metric from the eval-run judges setting, if it is there."""
    cur = setting(a, "eval_custom_judges", table="SETTINGS") or []
    keep = [x for x in cur if not str(x).startswith(f"{metric}@")]
    if keep != cur:   # cur is non-empty here, so the agent's row exists and this only updates it
        settings.set_setting(q, a, "eval_custom_judges", keep, "Judge versions scored inside every flywheel eval run (custom metrics)", db=FW)


@router.post("/api/judges/{metric}/delete")
def judge_delete(metric: str, agent: str = None):
    """Delete a judge from the app: it stops scoring, leaves eval runs and the list. Versions, scores and labels stay,
    so earlier results keep reading correctly, and it can be restored."""
    a = A(agent)
    if not q1(f"SELECT 1 AS X FROM {FW}.METRICS WHERE AGENT_ID = %s AND METRIC = %s AND TIER = 'B'", (a, metric)):
        raise HTTPException(404, "judge not found")
    q(f"UPDATE {FW}.METRICS SET ENABLED = FALSE, DELETED_AT = CURRENT_TIMESTAMP() WHERE AGENT_ID = %s AND METRIC = %s", (a, metric))
    unpromote(a, metric)
    return {"ok": True, "metric": metric}


@router.post("/api/judges/{metric}/restore")
def judge_restore(metric: str, agent: str = None):
    a = A(agent)
    r = q(f"UPDATE {FW}.METRICS SET ENABLED = TRUE, DELETED_AT = NULL WHERE AGENT_ID = %s AND METRIC = %s", (a, metric))
    if not r or not list(r[0].values())[0]:
        raise HTTPException(404, f"no judge called {metric}")
    return {"ok": True, "metric": metric}


@router.delete("/api/judges/{metric}")
def judge_purge(metric: str, confirm: bool = False, agent: str = None):
    """Permanently remove a judge that never scored or was labelled (e.g. created by mistake). Seeded judges and judges
    with history can only be deleted (hidden), not removed."""
    a = A(agent)
    if metric in JUDGE_METRICS:
        raise HTTPException(400, "built-in judges can be deleted but not removed permanently")
    n_scores, n_labels = judge_history(a, metric)
    if n_scores or n_labels:
        raise HTTPException(400, f"it has {n_scores} scores and {n_labels} labels: delete it instead, so that history stays")
    if not confirm:
        return {"would_remove": metric}
    unpromote(a, metric)
    q(f"DELETE FROM {FW}.JUDGE_VERSIONS WHERE AGENT_ID = %s AND METRIC = %s", (a, metric))
    q(f"DELETE FROM {FW}.METRICS WHERE AGENT_ID = %s AND METRIC = %s", (a, metric))
    return {"ok": True, "removed": metric}


# ------------------------------------------------------------------ prompt optimization (AI Function Studio)
# Same alignment loop as the eval-rubric-builder skill: judge version -> AI function JF_<metric> (one AI_COMPLETE,
# judge model pinned, one argument per prompt slot) -> train / holdout datasets from CAL_LABELS -> AI_FUNCTION_OPTIMIZATION
# (GEPA, prompt only) scored by JUDGE_AGREEMENT -> candidates read back with SHOW RUN METRICS / PARAMETERS ->
# the picked candidate becomes a new CANDIDATE judge version (never applied automatically).
SLOT_SQL = {"input": "t.QUESTION", "output": "t.ANSWER", "tool_info": "COALESCE(ti.TOOL_INFO, '(no tool calls)')",
            "instructions": "c.INSTRUCTIONS", "tools": "c.TOOLS_BLOCK", "sv_outline": "c.SV_OUTLINE", "rules": "c.RULES_BLOCK",
            "out_of_scope": "c.OOS_BLOCK", "missing_fields": "c.MISSING_BLOCK", "persona": "COALESCE(pc.PERSONA_CARD, '(persona unknown)')"}
SLOT_RE = re.compile(r"\{\{(" + "|".join(SLOT_SQL) + r")\}\}")
JUDGE_SYSTEM = ("You are a strict, consistent evaluator. Follow the rubric exactly. Score with one of 0, 0.33, 0.67, 1. "
                "(Optimization note: only the wording of these messages may change; keep the single AI_COMPLETE call.)")
JUDGE_SYSTEMS = {JUDGE_SYSTEM, "You are a strict, consistent evaluator. Follow the rubric exactly. Score with one of 0, 0.33, 0.67, 1."}
OPT_METRIC_UDF = "JUDGE_AGREEMENT_V2"   # per row 1 - |judge - label|: the experiment score is 1 - MAE
OPT_SCHEMA = ('{"type": "json", "schema": {"type": "object", "properties": {"score": {"type": "number", "description": '
              '"0, 0.33, 0.67 or 1"}, "reason": {"type": "string", "description": "one or two sentences citing the trace"}}, '
              '"required": ["score", "reason"], "additionalProperties": false}}')


def sql_lit(x):
    return "'" + str(x).replace("\\", "\\\\").replace("'", "''") + "'"


def prompt_to_concat(prompt):
    """'text {{input}} more' -> 'text ' || INPUT || ' more' (SQL), plus the argument order."""
    parts, args, pos = [], [], 0
    for m in SLOT_RE.finditer(prompt):
        if m.start() > pos:
            parts.append(sql_lit(prompt[pos:m.start()]))
        a = m.group(1).upper()
        parts.append(f"COALESCE({a}, '')")
        if a not in args:
            args.append(a)
        pos = m.end()
    if pos < len(prompt):
        parts.append(sql_lit(prompt[pos:]))
    return " || ".join(parts) or "''", args


def concat_to_prompt(expr, args):
    """Inverse of prompt_to_concat on an optimized body: string literals stay text, argument references become {{slot}}."""
    out, i, n = [], 0, len(expr)
    names = {a.upper() for a in args}
    while i < n:
        ch = expr[i]
        if ch == "'":
            j, buf = i + 1, []
            while j < n:
                if expr[j] == "\\" and j + 1 < n:
                    buf.append({"n": "\n", "t": "\t", "'": "'", "\\": "\\"}.get(expr[j + 1], expr[j + 1])); j += 2; continue
                if expr[j] == "'":
                    if j + 1 < n and expr[j + 1] == "'":
                        buf.append("'"); j += 2; continue
                    break
                buf.append(expr[j]); j += 1
            out.append("".join(buf)); i = j + 1
            continue
        m = re.match(r"[A-Za-z_][A-Za-z0-9_]*", expr[i:])
        if m:
            w = m.group(0)
            if w.upper() in names:
                out.append("{{" + w.lower() + "}}")
            i += len(w)
            continue
        i += 1
    return "".join(out)


def body_prompt(body, args):
    """Prompt text of an optimized function body: the user message content (system text, when changed, is prepended)."""
    def content(role):
        m = re.search(r"'role'\s*,\s*'" + role + r"'\s*,\s*'content'\s*,\s*(.*?)\)\s*(?:,\s*OBJECT_CONSTRUCT|\)\s*,|\)\s*\))", body, re.S | re.I)
        return concat_to_prompt(m.group(1), args) if m else None
    user = content("user")
    if user is None:
        return None
    system = content("system")
    return user if not system or system.strip() in JUDGE_SYSTEMS else system.strip() + "\n\n" + user


def body_is_prompt_only(body):
    """True when an optimized body is still one bare AI_COMPLETE(...) call: AI Function Studio may also rewrite the SQL
    around it (Snowflake Scripting blocks, CASE remapping of the score), which a judge prompt cannot carry."""
    b = re.sub(r"'(?:[^']|'')*'", "''", body or "")          # blank out string literals (prompt text)
    b = re.sub(r"--[^\n]*", "", b).strip().rstrip(";").strip()
    m = re.match(r"(?is)^SELECT\s+AI_COMPLETE\s*\(", b)
    if not m or len(re.findall(r"(?i)\bAI_COMPLETE\s*\(", b)) != 1:
        return False
    if re.search(r"(?i)\b(DECLARE|BEGIN|CASE|IFF|IFNULL|NVL|DECODE|FROM|WHERE|UNION|LET|RETURN)\b", b):
        return False
    depth = 0
    for i, ch in enumerate(b[m.end() - 1:]):
        depth += ch == "("
        depth -= ch == ")"
        if depth == 0:
            return b[m.end() - 1 + i + 1:].strip() == ""
    return False


def opt_names(a, metric):
    tag = datetime.now().strftime("%Y%m%d_%H%M%S")
    ag = re.sub(r"[^A-Z0-9]", "_", a.split(".")[-1].upper())[:20]
    base = f"{ag}_{metric.upper()}_{tag}"
    return {"fn": f"{FW}.JF_{base}", "train": f"{FW}.OPT_{base}_TRAIN", "hold": f"{FW}.OPT_{base}_HOLDOUT",
            "train_ds": f"{FW}.OPT_{base}_TRAIN_DS", "hold_ds": f"{FW}.OPT_{base}_HOLDOUT_DS",
            "exp": f"{FW}.OPT_{base}"}


class OptimizeReq(BaseModel):
    budget: str = "light"           # ultra-light | light | medium | heavy (AI Function Studio budgets)
    train: int = 60                 # TRAIN-split labels, balanced across the four bands as far as they go; the optimizer
                                    # itself uses half of them to learn from and half to validate rewrites
    holdout: int = 0                # HOLDOUT-split labels, natural mix; 0 = all available (studio limit 1,000)


OPT_MAX_ROWS = 1000                 # AI Function Studio dataset hard limit


@router.post("/api/judges/{metric}/optimize")
def judge_optimize(metric: str, b: OptimizeReq, agent: str = None):
    a = A(agent)
    if b.budget not in ("ultra-light", "light", "medium", "heavy"):
        raise HTTPException(400, "budget must be ultra-light, light, medium or heavy")
    j = q1(f"SELECT JUDGE_VERSION_ID, PROMPT, MODEL, APPLIES_TO FROM {FW}.V_ACTIVE_JUDGES WHERE AGENT_ID = %s AND METRIC = %s AND TIER = 'B'",
           (a, metric))
    if not j:
        raise HTTPException(404, f"no active version of {metric}")
    n_train_req = max(16, min(int(b.train), 500))
    n_hold_req = OPT_MAX_ROWS if not b.holdout else max(8, min(int(b.holdout), OPT_MAX_ROWS))
    nm = opt_names(a, metric)
    concat, args = prompt_to_concat(j["PROMPT"])
    if "OUTPUT" not in args and "TOOL_INFO" not in args:
        raise HTTPException(400, "the judge prompt must use {{output}} or {{tool_info}}")
    model = j["MODEL"] or settings.DEFAULT_MODEL

    def work(job):
        log = job["log"].append
        q(f"CALL {FW}.SEED_CAL_LABELS(%s)", (a,))
        cols = ", ".join(f"{SLOT_SQL[x.lower()]}::VARCHAR AS {x}" for x in args)
        # training: round-robin over the bands (rank within band first) so thin bands are fully used before the
        # common ones fill the rest; held-out: the natural mix, so its agreement reflects real traffic
        q(f"""CREATE TABLE {nm['train']} AS
              SELECT {cols}, l.LABEL_SCORE::VARCHAR AS LABEL, l.REQUEST_ID, l.LABEL_SOURCE
              FROM (SELECT *, ROW_NUMBER() OVER (PARTITION BY LABEL_SCORE ORDER BY LABEL_SOURCE = 'HUMAN' DESC, HASH(REQUEST_ID)) AS RN
                    FROM {FW}.V_CAL_LABELS WHERE AGENT_ID = %s AND METRIC = %s AND SPLIT = 'TRAIN') l
              JOIN {FW}.V_TRACES t ON t.AGENT_ID = l.AGENT_ID AND t.REQUEST_ID = l.REQUEST_ID
              LEFT JOIN {FW}.V_TRACE_TOOL_INFO ti ON ti.AGENT_ID = t.AGENT_ID AND ti.REQUEST_ID = t.REQUEST_ID
              LEFT JOIN {FW}.V_VERSION_CONTEXT c ON c.AGENT_ID = t.AGENT_ID AND c.VERSION_NAME = t.VERSION_NAME
              LEFT JOIN {FW}.V_TRACE_PERSONA_CARD pc ON pc.AGENT_ID = t.AGENT_ID AND pc.REQUEST_ID = t.REQUEST_ID
              WHERE t.QUESTION IS NOT NULL AND t.ANSWER IS NOT NULL
              ORDER BY l.RN, l.LABEL_SCORE LIMIT %s""", (a, metric, n_train_req))
        q(f"""CREATE TABLE {nm['hold']} AS
              SELECT {cols}, l.LABEL_SCORE::VARCHAR AS LABEL, l.REQUEST_ID, l.LABEL_SOURCE
              FROM {FW}.V_CAL_LABELS l
              JOIN {FW}.V_TRACES t ON t.AGENT_ID = l.AGENT_ID AND t.REQUEST_ID = l.REQUEST_ID
              LEFT JOIN {FW}.V_TRACE_TOOL_INFO ti ON ti.AGENT_ID = t.AGENT_ID AND ti.REQUEST_ID = t.REQUEST_ID
              LEFT JOIN {FW}.V_VERSION_CONTEXT c ON c.AGENT_ID = t.AGENT_ID AND c.VERSION_NAME = t.VERSION_NAME
              LEFT JOIN {FW}.V_TRACE_PERSONA_CARD pc ON pc.AGENT_ID = t.AGENT_ID AND pc.REQUEST_ID = t.REQUEST_ID
              WHERE l.AGENT_ID = %s AND l.METRIC = %s AND l.SPLIT = 'HOLDOUT' AND t.QUESTION IS NOT NULL AND t.ANSWER IS NOT NULL
              ORDER BY HASH(l.REQUEST_ID) LIMIT %s""", (a, metric, n_hold_req))
        n_tr = q1(f"SELECT COUNT(*) AS N FROM {nm['train']}")["N"]
        n_ho = q1(f"SELECT COUNT(*) AS N FROM {nm['hold']}")["N"]
        log(f"datasets: {n_tr} train, {n_ho} held-out labels")
        if n_tr < 16 or n_ho < 8:
            raise RuntimeError(f"not enough labels to optimize ({n_tr} training, {n_ho} held-out; need 16 and 8). "
                               "Pick a ground-truth metric for the judge, or label more traces in Lab -> Calibration.")
        sig = ", ".join(f"{x} VARCHAR" for x in args)
        q(f"""CREATE AI FUNCTION {nm['fn']}({sig})
              RETURNS VARIANT
              COMMENT = {sql_lit(f'LLM judge {metric} ({j["JUDGE_VERSION_ID"]}, agent {a}); returns score 0-1 and reason. '
                                 'Optimize only the wording of the system and user messages; keep the body a single AI_COMPLETE call '
                                 'with no SQL before or after it.')}
              AS
              $$
                  SELECT AI_COMPLETE(
                      model => {sql_lit(model)},
                      messages => ARRAY_CONSTRUCT(
                          OBJECT_CONSTRUCT('role', 'system', 'content', {sql_lit(JUDGE_SYSTEM)}),
                          OBJECT_CONSTRUCT('role', 'user', 'content', {concat})
                      ),
                      response_format => PARSE_JSON({sql_lit(OPT_SCHEMA)})
                  )
              $$""")
        sel = ", ".join(args) + ", LABEL"
        for tbl, ds in ((nm["train"], nm["train_ds"]), (nm["hold"], nm["hold_ds"])):
            q(f"CREATE DATASET {ds}")
            q(f"ALTER DATASET {ds} ADD VERSION 'V1' FROM (SELECT {sel} FROM {tbl})")
        amap = "\n".join(f"          {x}: {x}" for x in args)
        q(f"""CREATE EXPERIMENT {nm['exp']}
              TYPE = 'AI_FUNCTION_OPTIMIZATION'
              FROM SPECIFICATION $$
    function:
      function_name: {nm['fn']}
    metrics:
      - name: custom
        custom_udf: {FW}.{OPT_METRIC_UDF}
    dataset:
      name: {nm['train_ds']}
      version: V1
      column_mapping:
        argument_mapping:
{amap}
        ground_truth: LABEL
      holdout_data: {nm['hold_ds']}
      holdout_version: V1
    optimization:
      models: [{model}]
      reflection_model: {model}
      strategy: quality_first
      budget: {b.budget}
      algorithm: GEPA
  $$""")
        q(f"EXECUTE EXPERIMENT {nm['exp']}")
        q(f"""INSERT INTO {FW}.OPTIMIZATIONS (AGENT_ID, EXPERIMENT, METRIC, JUDGE_VERSION_ID, FUNCTION_NAME, ARGS, N_TRAIN, N_HOLDOUT,
                                                    BUDGET, METRIC_UDF)
              SELECT %s, %s, %s, %s, %s, PARSE_JSON(%s), %s, %s, %s, %s""",
          (a, nm["exp"], metric, j["JUDGE_VERSION_ID"], nm["fn"], json.dumps(args), n_tr, n_ho, b.budget, OPT_METRIC_UDF))
        log(f"experiment {nm['exp']} started")
        return {"experiment": nm["exp"]}

    return background("optimize", work, metric=metric, judge_version_id=j["JUDGE_VERSION_ID"])


@router.get("/api/judges/{metric}/labels")
def judge_labels_inventory(metric: str, agent: str = None):
    """Labels per split and band (ground truth vs yours) and the average size of one example, for the Optimize sizes."""
    a = A(agent)
    rows = qs(f"""SELECT SPLIT, LABEL_SOURCE, LABEL_SCORE, COUNT(*) AS N FROM {FW}.V_CAL_LABELS
                  WHERE AGENT_ID = %s AND METRIC = %s GROUP BY 1, 2, 3""", (a, metric))
    inv = {"TRAIN": {"n": 0, "human": 0, "bands": {}}, "HOLDOUT": {"n": 0, "human": 0, "bands": {}}}
    for r in rows:
        x = inv.setdefault(r["SPLIT"], {"n": 0, "human": 0, "bands": {}})
        x["n"] += r["N"]
        x["human"] += r["N"] if r["LABEL_SOURCE"] == "HUMAN" else 0
        k = str(min(BANDS, key=lambda v: abs(v - float(r["LABEL_SCORE"]))))
        x["bands"][k] = x["bands"].get(k, 0) + r["N"]
    j = q1(f"SELECT PROMPT FROM {FW}.V_ACTIVE_JUDGES WHERE AGENT_ID = %s AND METRIC = %s", (a, metric))
    slots = [m.group(1) for m in SLOT_RE.finditer(j.get("PROMPT") or "")]
    size = None
    if slots:
        expr = " + ".join(f"COALESCE(LENGTH({SLOT_SQL[x]}), 0)" for x in dict.fromkeys(slots)) + f" + {len(SLOT_RE.sub('', j['PROMPT']))}"
        size = q1(f"""SELECT AVG({expr}) AS C FROM (SELECT * FROM {FW}.V_CAL_LABELS WHERE AGENT_ID = %s AND METRIC = %s
                          ORDER BY HASH(REQUEST_ID) LIMIT 30) l
                      JOIN {FW}.V_TRACES t ON t.AGENT_ID = l.AGENT_ID AND t.REQUEST_ID = l.REQUEST_ID
                      LEFT JOIN {FW}.V_TRACE_TOOL_INFO ti ON ti.AGENT_ID = t.AGENT_ID AND ti.REQUEST_ID = t.REQUEST_ID
                      LEFT JOIN {FW}.V_VERSION_CONTEXT c ON c.AGENT_ID = t.AGENT_ID AND c.VERSION_NAME = t.VERSION_NAME
              LEFT JOIN {FW}.V_TRACE_PERSONA_CARD pc ON pc.AGENT_ID = t.AGENT_ID AND pc.REQUEST_ID = t.REQUEST_ID""",
                  (a, metric)).get("C")
    return {"splits": inv, "avg_chars": size, "avg_tokens": int(size / 4) if size else None, "max_rows": OPT_MAX_ROWS}


def agreement_stats(pairs):
    """Same reading CALIBRATE gives: quadratic-weighted kappa over the 4 bands, same-band share, MAE, mean
    signed gap (judge - label; > 0 = lenient). pairs = [(label, judge)]."""
    idx = lambda v: min(range(len(BANDS)), key=lambda i: abs(BANDS[i] - float(v)))  # noqa: E731
    pairs = [(float(x), float(y)) for x, y in pairs if x is not None and y is not None]
    n, k = len(pairs), len(BANDS)
    if not n:
        return None
    obs = [[0.0] * k for _ in range(k)]
    for x, y in pairs:
        obs[idx(x)][idx(y)] += 1
    ha = [sum(obs[i]) for i in range(k)]
    hb = [sum(obs[i][j] for i in range(k)) for j in range(k)]
    num_ = sum(((i - j) ** 2) / ((k - 1) ** 2) * obs[i][j] for i in range(k) for j in range(k))
    den = sum(((i - j) ** 2) / ((k - 1) ** 2) * ha[i] * hb[j] / n for i in range(k) for j in range(k))
    return {"n": n, "kappa": (1 - num_ / den) if den else (1.0 if num_ == 0 else 0.0),
            "band_agreement": sum(1 for x, y in pairs if idx(x) == idx(y)) / n,
            "mae": sum(abs(x - y) for x, y in pairs) / n, "bias": sum(y - x for x, y in pairs) / n}


def run_detail_stats(exp, run):
    """Held-out (split = test) rows of one optimization run, from its eval_detail.json, as agreement statistics."""
    db_, sch, ex = exp.split(".")
    c = conn().cursor()
    try:
        c.execute(f"USE SCHEMA {db_}.{sch}")
        c.execute("CREATE TEMPORARY FILE FORMAT IF NOT EXISTS FW_EVAL_DETAIL_JSON TYPE = JSON STRIP_OUTER_ARRAY = TRUE")
        c.execute(f"""SELECT $1:expected::STRING, $1:predicted::STRING FROM 'snow://experiment/{ex}/versions/{run}/eval_detail.json'
                      (FILE_FORMAT => FW_EVAL_DETAIL_JSON) WHERE $1:split::STRING = 'test' AND TRIM(COALESCE($1:predicted::STRING, '')) <> ''""")
        rows = c.fetchall()
    finally:
        c.close()
    def score(p):
        try:
            v = json.loads(p)
        except Exception:  # noqa: BLE001
            m = re.search(r'"score"\s*:\s*(-?\d+(?:\.\d+)?)', p or "")
            return float(m.group(1)) if m else None
        while isinstance(v, (list, dict)) and not (isinstance(v, dict) and "score" in v):
            v = (v[0] if v else None) if isinstance(v, list) else next(iter(v.values()), None)
        return float(v["score"]) if isinstance(v, dict) and v.get("score") is not None else None
    return agreement_stats([(e, score(p)) for e, p in rows])


def run_rows(sql):
    """SHOW ... results as dicts with lower-case keys (column names differ in case across SHOW commands)."""
    return [{k.lower(): v for k, v in r.items()} for r in q(sql)]


def collect_optimization(o):
    """Every run of an experiment with its status, scores and role (seed / accepted / rejected), plus whether the
    optimizer is done (DESCRIBE EXPERIMENT execution_status) and its Pareto frontier. Run parameters (function body,
    run_type) are read once per committed run and cached in RESULT."""
    exp, args = o["EXPERIMENT"], jv(o["ARGS"]) or []
    cache = {r["run"]: r for r in ((jv(o["RESULT"]) or {}).get("runs") or []) if r.get("params_read")}
    d = (run_rows(f"DESCRIBE EXPERIMENT {exp}") or [{}])[0]
    summ = d.get("summary")
    try:
        summ = jv(summ) if not isinstance(summ, str) else json.loads(summ)
    except Exception:  # noqa: BLE001 - Python-repr string on some drivers
        import ast
        summ = ast.literal_eval(summ) if summ else {}
    frontier = set((summ or {}).get("pareto_frontier_runs") or [])
    out = []
    for r in run_rows(f"SHOW RUNS IN EXPERIMENT {exp}"):
        name = r.get("name")
        if name == "SUMMARY":
            continue
        meta = r.get("metadata")
        if isinstance(meta, str):
            try:
                meta = json.loads(meta)
            except Exception:  # noqa: BLE001
                import ast
                meta = ast.literal_eval(meta)
        meta = meta or {}
        st = (meta.get("status") or "").upper()
        mets = {k: (v.get("value") if isinstance(v, dict) else v) for k, v in (meta.get("metrics") or {}).items()}
        row = {**cache.get(name, {}), "run": name, "status": st, "val_score": mets.get("val_score"),
               "test_score": mets.get("test_score"), "cost_vs_seed": mets.get("cost_compared_to_seed"), "is_frontier": name in frontier}
        if st == "FINISHED" and row.get("test_score") is not None and not row.get("stats_read"):
            try:
                row.update(stats=run_detail_stats(exp, name), stats_read=True)
            except Exception as e:  # noqa: BLE001 - per-row file not readable on this account
                row.update(stats=None, stats_read=True, stats_error=str(e)[:200])
        if st in ("FINISHED", "FAILED") and name not in cache:
            pars = {m.get("name"): m.get("value") for m in run_rows(f"SHOW RUN PARAMETERS IN EXPERIMENT {exp} RUN {name}")}
            body = pars.get("function_impl")
            row.update(params_read=True, body=body, prompt=body_prompt(body, args) if body else None,
                       prompt_only=body_is_prompt_only(body) if body else False,
                       run_type=pars.get("run_type"), parent=pars.get("parent_candidate"), error=pars.get("error_message"))
        out.append(row)
    out.sort(key=lambda x: (x["run"] != "SEED", int(x["run"].split("_")[1]) if x["run"].startswith("ITER_") else 0))
    status = str(d.get("execution_status") or "").upper()
    done = status in ("COMPLETED", "FAILED", "CANCELLED")
    return out, done, ("FAILED" if status in ("FAILED", "CANCELLED") else "FINISHED")


@router.get("/api/judges/{metric}/optimizations")
def judge_optimizations(metric: str, agent: str = None):
    a = A(agent)
    rows = qs(f"SELECT * FROM {FW}.OPTIMIZATIONS WHERE AGENT_ID = %s AND METRIC = %s ORDER BY STARTED_AT DESC LIMIT 10", (a, metric))
    acct = q1("SELECT CURRENT_ORGANIZATION_NAME() AS O, CURRENT_ACCOUNT_NAME() AS A")
    for o in rows:
        if o["STATUS"] == "RUNNING":
            try:
                runs, done, end = collect_optimization(o)
                st = end if done else "RUNNING"
                res = {"runs": runs}
                q(f"UPDATE {FW}.OPTIMIZATIONS SET STATUS = %s, RESULT = PARSE_JSON(%s), "
                  f"FINISHED_AT = IFF(%s = 'RUNNING', NULL, CURRENT_TIMESTAMP()) WHERE AGENT_ID = %s AND EXPERIMENT = %s",
                  (st, json.dumps(res, default=str), st, a, o["EXPERIMENT"]))
                o["STATUS"], o["RESULT"] = st, res
            except Exception as e:  # noqa: BLE001 - experiment may not be visible yet
                o["RESULT"] = {**(jv(o["RESULT"]) or {"runs": []}), "error": str(e)[:300]}
        else:
            o["RESULT"] = jv(o["RESULT"]) or {"runs": []}
            todo = [r for r in o["RESULT"].get("runs", []) if r.get("test_score") is not None and not r.get("stats_read")]
            for r in todo:
                try:
                    r.update(stats=run_detail_stats(o["EXPERIMENT"], r["run"]), stats_read=True)
                except Exception as e:  # noqa: BLE001
                    r.update(stats=None, stats_read=True, stats_error=str(e)[:200])
            if todo:
                q(f"UPDATE {FW}.OPTIMIZATIONS SET RESULT = PARSE_JSON(%s) WHERE AGENT_ID = %s AND EXPERIMENT = %s",
                  (json.dumps(o["RESULT"], default=str), a, o["EXPERIMENT"]))
        o["ARGS"] = jv(o["ARGS"])
        db_, sch, ex = o["EXPERIMENT"].split(".")
        from urllib.parse import quote
        param = quote(f"0:{quote(db_, safe='')}/{quote(sch, safe='')}/{quote(ex, safe='')}", safe="")
        o["URL"] = (f"https://app.snowflake.com/{(acct.get('O') or '').lower()}/{(acct.get('A') or '').lower()}"
                    f"/#/cortex/ai-functions/optimizations/details?optimization={param}")
    return rows


class ApplyReq(BaseModel):
    experiment: str
    run: str
    prompt_only: bool = False   # the rewrite also changed SQL around the prompt; take just its prompt (re-measured after)


@router.post("/api/judges/{metric}/optimizations/apply")
def judge_optimization_apply(metric: str, b: ApplyReq, agent: str = None):
    """Save the chosen candidate's prompt as a new CANDIDATE version of the judge (raw prompt; no rubric form)."""
    a = A(agent)
    o = q1(f"SELECT * FROM {FW}.OPTIMIZATIONS WHERE AGENT_ID = %s AND METRIC = %s AND EXPERIMENT = %s", (a, metric, b.experiment))
    if not o:
        raise HTTPException(404, "unknown optimization")
    # claim the optimization first so a double click cannot save the same rewrite twice
    claimed = q(f"""UPDATE {FW}.OPTIMIZATIONS SET STATUS = 'APPLYING' WHERE AGENT_ID = %s AND EXPERIMENT = %s AND STATUS = 'FINISHED'""",
                (a, b.experiment))
    if not claimed or not list(claimed[0].values())[0]:
        raise HTTPException(409, f"already applied as {o.get('NEW_VERSION') or 'a new version'}")
    runs = (jv(o["RESULT"]) or {}).get("runs", [])
    r = next((x for x in runs if x["run"] == b.run), None)
    if not r or not r.get("prompt") or (not body_is_prompt_only(r.get("body")) and not b.prompt_only):
        q(f"UPDATE {FW}.OPTIMIZATIONS SET STATUS = 'FINISHED' WHERE AGENT_ID = %s AND EXPERIMENT = %s", (a, b.experiment))
        raise HTTPException(400, f"{b.run} changes the SQL around the prompt (or has no readable prompt), so it cannot become a judge prompt")
    ctx = [k for k, _, ph in CONTEXT_BLOCKS if ph in r["prompt"]]
    score = r.get("test_score") if r.get("test_score") is not None else r.get("val_score")
    wrapped = not body_is_prompt_only(r.get("body"))
    vid = save_version(a, metric, r["prompt"], ctx, None,
                       f"optimized by AI Function Studio ({b.experiment.split('.')[-1]} {b.run}, agreement {score}"
                       + ("; prompt only, its SQL wrapper was dropped" if wrapped else "") + ")")
    q(f"UPDATE {FW}.OPTIMIZATIONS SET STATUS = 'APPLIED', NEW_VERSION = %s WHERE AGENT_ID = %s AND EXPERIMENT = %s",
      (vid, a, b.experiment))
    # the optimizer's score is partial-credit agreement on its own held-out sample; the freeze gate needs kappa and
    # same-band agreement from the new version on the held-out labels, so measure right away
    job = judge_calibrate(metric, CalibrateReq(max_traces=60), agent=a)
    return {"judge_version_id": vid, "measure_job_id": job["job_id"]}


# ------------------------------------------------------------------ calibration (label every judge on one trace)
@router.get("/api/calibration/queue")
def calibration_queue(agent: str = None, source: str = None, limit: int = 40):
    """Traces the active judges scored, fewest human labels first, then the most uncertain (mid-band) scores."""
    a = A(agent)
    sf, sp = (" AND t.SOURCE = %s", (source.upper(),)) if source else ("", ())
    return qs(f"""SELECT s.REQUEST_ID, ANY_VALUE(LEFT(t.QUESTION, 240)) AS QUESTION, ANY_VALUE(t.SOURCE) AS SOURCE, ANY_VALUE(t.ALIAS) AS ALIAS,
                         ANY_VALUE(t.START_TS) AS START_TS, COUNT(DISTINCT s.METRIC) AS JUDGED, COUNT(DISTINCT l.METRIC) AS LABELED,
                         MIN(s.SCORE) AS MIN_SCORE, MIN(ABS(s.SCORE - 0.5)) AS CERTAINTY
                  FROM {FW}.SCORES s
                  JOIN {FW}.V_ACTIVE_JUDGES j ON j.AGENT_ID = s.AGENT_ID AND j.JUDGE_VERSION_ID = s.JUDGE_VERSION_ID AND j.TIER = 'B'
                  JOIN {FW}.V_TRACES t ON t.AGENT_ID = s.AGENT_ID AND t.REQUEST_ID = s.REQUEST_ID
                  LEFT JOIN {FW}.CAL_LABELS l ON l.AGENT_ID = s.AGENT_ID AND l.REQUEST_ID = s.REQUEST_ID AND l.METRIC = s.METRIC
                       AND l.LABEL_SOURCE = 'HUMAN'
                  WHERE s.AGENT_ID = %s{sf}
                  GROUP BY 1
                  ORDER BY LABELED >= JUDGED, LABELED, CERTAINTY, START_TS DESC
                  LIMIT %s""", (a, *sp, max(1, min(int(limit), 200))))


@router.get("/api/calibration/trace/{request_id}")
def calibration_trace(request_id: str, agent: str = None):
    """Every enabled reference-free judge on one trace: the active judge's score and reason, the human label, the Tier A label."""
    a = A(agent)
    ms = judge_metrics(a)
    jud = {r["METRIC"]: r for r in qs(f"""SELECT s.METRIC, s.SCORE, s.REASON, s.JUDGE_VERSION_ID, j.STATUS FROM {FW}.SCORES s
                JOIN {FW}.V_ACTIVE_JUDGES j ON j.AGENT_ID = s.AGENT_ID AND j.JUDGE_VERSION_ID = s.JUDGE_VERSION_ID
                WHERE s.AGENT_ID = %s AND s.REQUEST_ID = %s""", (a, request_id))}
    lab = {}
    for r in qs(f"""SELECT METRIC, LABEL_SOURCE, LABEL_SCORE, NOTE, LABELER, SOURCE_DETAIL FROM {FW}.CAL_LABELS
                    WHERE AGENT_ID = %s AND REQUEST_ID = %s""", (a, request_id)):
        lab.setdefault(r["METRIC"], {})[r["LABEL_SOURCE"]] = r
    desc = {r["METRIC"]: r for r in qs(f"SELECT METRIC, DESCRIPTION, APPLIES_TO FROM {FW}.METRICS WHERE AGENT_ID = %s", (a,))}
    labels = judge_labels(a)
    return {"bands": BANDS, "compare": trace_compare(a, request_id),
            "metrics": [{"metric": m, "label": labels.get(m, m), "description": desc.get(m, {}).get("DESCRIPTION"),
                         "applies_to": desc.get(m, {}).get("APPLIES_TO"), "judge": jud.get(m),
                         "human": lab.get(m, {}).get("HUMAN"), "tier_a": lab.get(m, {}).get("TIER_A")} for m in ms]}


def trace_compare(a, request_id):
    """What a labeler compares, side by side: what the agent did (answer, tools, each SQL it ran with its result) vs what
    was expected (eval: the eval question's expected answer, expected tools and governed SQL; simulated: the planted
    concepts and failure)."""
    t = q1(f"""SELECT REQUEST_ID, SOURCE, ALIAS, START_TS, QUESTION, ANSWER, TOOLS_USED, N_SQL, N_SQL_ERRORS
               FROM {FW}.V_TRACES WHERE AGENT_ID = %s AND REQUEST_ID = %s""", (a, request_id)) or {}
    # the agent's SQL with its parsed result table, from the same parsing the trace view uses (one entry per distinct query)
    sql, seen = [], set()
    for st in trace(request_id, agent=a)["steps"]:
        if st.get("SQL_TEXT") and st["SQL_TEXT"] not in seen and (st.get("RESULT_TABLE") or not any(x["sql"] == st["SQL_TEXT"] for x in sql)):
            seen.add(st["SQL_TEXT"])
            sql.append({"tool": st.get("TOOL_NAME"), "sql": st["SQL_TEXT"], "status": st.get("STATUS"), "result": st.get("RESULT_TABLE")})
    expected = None
    e = q1(f"""SELECT q.QUESTION_ID, q.QUESTION_TEXT, q.GROUND_TRUTH, q.EVIDENCE, q.ORIGIN FROM {FW}.RUN_RESULTS rr
               JOIN {FW}.QUESTIONS q ON q.AGENT_ID = rr.AGENT_ID AND q.QUESTION_ID = rr.QUESTION_ID
               WHERE rr.AGENT_ID = %s AND rr.REQUEST_ID = %s LIMIT 1""", (a, request_id))
    if e:
        gt, ev = jv(e["GROUND_TRUTH"]) or {}, jv(e["EVIDENCE"]) or {}
        out = gt.get("ground_truth_output") or ""
        must = out.split("Must:", 1)[1].strip() if "Must:" in out else None
        expected = {"kind": "eval", "question_id": e["QUESTION_ID"], "origin": e["ORIGIN"],
                    "answer": out.split("Must:", 1)[0].strip() if must else out, "must": must,
                    "tools": [x.get("tool_name") for x in gt.get("ground_truth_invocations") or [] if x.get("tool_name")],
                    "min_data_calls": gt.get("min_data_calls"), "sql": ev.get("sql"), "rows": ev.get("rows")}
    else:
        p_ = q1(f"""SELECT PLANTED_CONCEPTS, PLANTED_FAILURE FROM {FW}.V_SIM_TRUTH WHERE AGENT_ID = %s AND REQUEST_ID = %s""", (a, request_id))
        if p_:
            names = {r["CONCEPT_ID"]: r["NAME"] for r in qs(f"SELECT CONCEPT_ID, NAME FROM {FW}.CONCEPTS WHERE AGENT_ID = %s", (a,))}
            expected = {"kind": "sim", "failure": p_["PLANTED_FAILURE"], "failure_label": sim.LABELS.get(p_["PLANTED_FAILURE"]),
                        "concepts": [names.get(c, c) for c in (jv(p_["PLANTED_CONCEPTS"]) or [])]}
    tools = jv(t.get("TOOLS_USED")) or []
    return {"question": t.get("QUESTION"), "answer": t.get("ANSWER"), "source": t.get("SOURCE"), "alias": t.get("ALIAS"),
            "start": t.get("START_TS"), "tools": tools if isinstance(tools, list) else [tools], "n_sql": t.get("N_SQL"),
            "n_sql_errors": t.get("N_SQL_ERRORS"), "sql": sql, "expected": expected}


class TraceLabels(BaseModel):
    request_id: str
    labels: list[dict]       # [{metric, score: 0 | 0.33 | 0.67 | 1, note}]


@router.post("/api/calibration/labels")
def calibration_labels(b: TraceLabels, agent: str = None):
    a = A(agent)
    ms = set(judge_metrics(a))
    done = 0
    for x in b.labels:
        if x.get("metric") not in ms:
            raise HTTPException(400, f"unknown judge {x.get('metric')}")
        sc = x.get("score")
        if sc is None or min(abs(float(sc) - v) for v in BANDS) > 0.01:
            raise HTTPException(400, "score must be one of 0 / 0.33 / 0.67 / 1")
    for x in b.labels:
        q(f"CALL {FW}.ADD_HUMAN_LABEL(%s, %s, %s, %s, %s)", (a, b.request_id, x["metric"], float(x["score"]), x.get("note")))
        done += 1
    return {"ok": True, "labeled": done}


def register(app):
    router.register(app)
