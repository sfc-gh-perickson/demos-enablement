"""Simulated traffic and on-demand loop runs."""
import json
import time

from fastapi import HTTPException
from pydantic import BaseModel

import sim
from common import Routes, A, FW, JOBS, background, conn, jv, new_conn, procs, q, q1, qs, setting

router = Routes()


# ------------------------------------------------------------------ simulate (one button)
class SimReq(BaseModel):
    n: int = 20
    mix: dict | None = None                 # {failure_type: weight}; omitted = sim.DEFAULT_MIX
    personas: dict | None = None            # {persona_id: weight}; omitted = the persona cards' own traffic weights
    types: dict | list[str] | None = None   # {type_concept_id: weight} or ids (equal weights); omitted = all equally
    concepts: dict | None = None            # {"mode": "all" | "gaps" | "pick", "ids": [...]}
    split: dict | None = None               # {alias: weight}; omitted = the traffic_split setting / production
    feedback_share: float | None = None     # share of turns that get thumbs up/down; omitted = sim.FEEDBACK_SHARE
    workers: int = 4
    feedback: bool = True
    seed: int | None = None


def _sim_kw(b):
    return dict(mix=b.mix, personas=b.personas, types=b.types, concepts=b.concepts, seed=b.seed)


@router.post("/api/simulate")
def simulate(b: SimReq, agent: str = None):
    if not 1 <= b.n <= 300:
        raise HTTPException(400, "n must be 1..300")
    jid = sim.start(q, conn(), new_conn, A(agent), n=b.n, workers=max(1, min(b.workers, 8)), feedback=b.feedback,
                    split={k: v for k, v in (b.split or {}).items() if v} or None, feedback_share=b.feedback_share, **_sim_kw(b))
    return sim.JOBS[jid]


@router.post("/api/simulate/preview")
def simulate_preview(b: SimReq, agent: str = None):
    """Counts per persona / kind / question type / concept / version that this distribution produces (no LLM, nothing sent)."""
    if not 1 <= b.n <= 300:
        raise HTTPException(400, "n must be 1..300")
    try:
        return sim.preview(qs, A(agent), b.n, split={k: v for k, v in (b.split or {}).items() if v} or None, **_sim_kw(b))
    except RuntimeError as e:
        raise HTTPException(400, str(e)) from e


SIM_PRESETS = {  # failure mixes a demo usually wants
    "realistic": sim.DEFAULT_MIX,
    "clean": {"NONE": 1},
    "stress": {"NONE": 0.1, "AMBIGUOUS_TERM": 0.2, "UNMODELED": 0.15, "RELATIVE_DATE": 0.15, "OUT_OF_SCOPE": 0.1, "REPHRASE": 0.15, "MULTI_INTENT": 0.15},
    "ambiguity": {"NONE": 0.3, "AMBIGUOUS_TERM": 0.5, "MULTI_INTENT": 0.2},
}


@router.get("/api/simulate/options")
def simulate_options(agent: str = None):
    """Everything the distribution controls need: dimensions, their defaults, and concept coverage."""
    a = A(agent)
    ag = q1(f"SELECT PROD_ALIAS FROM {FW}.AGENTS WHERE AGENT_ID = %s", (a,)) or {}
    aliases = sorted({al.upper() for r in qs(f"SELECT ALIASES FROM {FW}.AGENT_VERSIONS WHERE AGENT_ID = %s", (a,))
                      for al in (jv(r["ALIASES"]) or []) if al and al.upper() not in ("NONE", "LAST", "FIRST")})
    split = setting(a, "traffic_split") or {(ag.get("PROD_ALIAS") or "").upper(): 1}
    split = {k.upper(): v for k, v in (json.loads(split) if isinstance(split, str) else split).items() if k.upper() in aliases}
    if not split:  # setting names versions this agent does not have: sim.run falls back to production, so default to that
        split = {(ag.get("PROD_ALIAS") or "").upper(): 1}
    cat = sim.failure_catalog(qs, a)
    biz = qs(f"""SELECT c.CONCEPT_ID, c.NAME, COALESCE(f.PROD_TRACES, 0) AS PROD, COALESCE(f.EVAL_ROWS, 0) AS EVAL_ROWS
                 FROM {FW}.CONCEPTS c LEFT JOIN {FW}.COVERAGE f ON f.AGENT_ID = c.AGENT_ID AND f.CONCEPT_ID = c.CONCEPT_ID
                 WHERE c.AGENT_ID = %s AND c.LAYER = 'business' AND c.STATUS NOT IN ('retired', 'rejected', 'proposed')
                   AND COALESCE(c.IS_MODELED, TRUE) ORDER BY PROD DESC, c.NAME""", (a,))
    return {"personas": [{"id": p["PERSONA_ID"], "name": p["NAME"], "weight": float(p["WEIGHT"] or 1)}
                         for p in qs(f"SELECT PERSONA_ID, NAME, WEIGHT FROM {FW}.PERSONAS WHERE AGENT_ID = %s AND STATUS <> 'rejected' ORDER BY WEIGHT DESC NULLS LAST, NAME", (a,))],
            "failures": [{"id": f["type"], "name": f["label"], "weight": f["weight"], "available": f["available"], "examples": f["examples"]} for f in cat],
            "types": [{"id": t["CONCEPT_ID"], "name": t["NAME"]} for t in qs(
                f"SELECT CONCEPT_ID, NAME FROM {FW}.CONCEPTS WHERE AGENT_ID = %s AND LAYER = 'intent_type' AND STATUS NOT IN ('retired', 'rejected', 'proposed') ORDER BY NAME", (a,))],
            "concepts": [{"id": c["CONCEPT_ID"], "name": c["NAME"], "prod": c["PROD"], "eval": c["EVAL_ROWS"]} for c in biz],
            "versions": [{"id": al, "weight": float(split.get(al, 0)), "prod": al == (ag.get("PROD_ALIAS") or "").upper()} for al in aliases],
            "feedback_share": sim.FEEDBACK_SHARE, "presets": SIM_PRESETS}


@router.get("/api/simulate")
def sim_jobs(agent: str = None):
    a = A(agent)
    batches = qs(f"""SELECT BATCH_ID, MIN(SENT_AT) AS STARTED, COUNT(*) AS TURNS, COUNT_IF(STATUS = 'DONE') AS DONE,
                            COUNT(REQUEST_ID) AS MATCHED, COUNT(FEEDBACK_POSITIVE) AS FEEDBACK,
                            ARRAY_UNIQUE_AGG(PLANTED_FAILURE) AS FAILURES
                     FROM {FW}.SIM_RUNS WHERE AGENT_ID = %s GROUP BY 1 ORDER BY 2 DESC LIMIT 20""", (a,))
    live = [j for j in sim.JOBS.values() if j["agent_id"] == a]
    try:
        catalog = sim.failure_catalog(qs, a)  # connection's database is the flywheel DB
    except Exception as e:  # noqa: BLE001
        catalog = [{"type": "ERROR", "label": str(e)[:200], "available": False, "examples": []}]
    return {"jobs": sorted(live, key=lambda j: -j["started"]), "batches": batches, "failure_types": catalog}


# ------------------------------------------------------------------ loop (derived steps on demand)
# Derived steps on demand. RUN_LOOP (step 5) is used when deployed; otherwise the per-step procs below run in
# order. The task DAG is suspended by default and runs the same procs.
LOOP = [  # (step, [(proc, extra args after AGENT_ID), ...]) - first proc that exists runs
    ("RESOLVE", [("RESOLVE_INTENTS", (200, False))]),
    ("JUDGE", [("SCORE_TRACES", (200, None, None))]),
    ("ONTOLOGY", [("MINE_CONCEPTS", ())]),
    ("ESCALATE", [("RUN_ESCALATE", ()), ("ESCALATE_INCREMENTAL", ()), ("ESCALATE", ())]),
]


class LoopReq(BaseModel):
    steps: list[str] | None = None   # subset of schemas, e.g. ["RESOLVE", "JUDGE"]


@router.post("/api/loop")
def loop(b: LoopReq, agent: str = None):
    a = A(agent)
    cur = JOBS.get(LOOP_JOBS.get(a) or "")
    if cur and cur["status"] == "RUNNING":   # one loop per agent at a time; a second click watches the first
        return cur
    have_master = not b.steps and any(p["PROCEDURE_NAME"] == "RUN_LOOP" for p in procs())

    def run(j):
        if have_master:
            # one RUN_LOOP call per step, so the job log shows progress instead of one silent multi-minute call
            steps = setting(a, "loop_steps") \
                or ["resolve", "assets", "personas", "judge", "mine", "link_runs", "tag_questions", "escalate", "facts", "experiment_compute"]
            done = []
            for st in steps:
                j["log"].append(f"{time.strftime('%H:%M:%S')} {st}")
                j["step"] = st
                r = q1(f"CALL {FW}.RUN_LOOP(%s, PARSE_JSON(%s))", (a, json.dumps([st])))
                res = jv(next(iter(r.values()), {})) if r else {}
                done += (res or {}).get("steps") or [{"step": st, "status": "UNKNOWN"}]
                bad = [x for x in done[-1:] if str(x.get("status")).upper() not in ("OK", "DONE", "SKIPPED")]
                if bad:
                    j["log"].append(f"   {st} failed: {str(bad[0].get('error') or bad[0])[:160]}")
            return {"steps": done}
        out = []
        for schema, cands in LOOP:
            if b.steps and schema not in [x.upper() for x in b.steps]:
                continue
            have = {p["PROCEDURE_NAME"] for p in procs()}  # all procs live in the flywheel schema
            hit = next(((n, extra) for n, extra in cands if n in have), None)
            if not hit:
                continue
            name, extra = hit
            j["log"].append(f"{time.strftime('%H:%M:%S')} CALL {schema}.{name}")
            t = time.time()
            try:
                ph = ", ".join(["%s"] * (1 + len(extra)))
                r = q(f"CALL {FW}.{name}({ph})", (a, *extra))
                out.append({"step": f"{schema}.{name}", "sec": round(time.time() - t, 1), "result": r})
            except Exception as e:  # noqa: BLE001 keep going; later steps tolerate partial input
                out.append({"step": f"{schema}.{name}", "error": str(e)[:400]})
        if not out:
            raise RuntimeError("no derived-step procedures deployed yet")
        return out

    job = background("loop", run, agent_id=a)
    LOOP_JOBS[a] = job["job_id"]
    return job


LOOP_JOBS = {}


def register(app):
    router.register(app)
