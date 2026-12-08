"""Traffic simulator for the intent flywheel (one button in the app, run in a FastAPI background thread).

Pipeline per batch:
  1. plan   persona x taxonomy topic x ontology concept specs, each with an optional planted failure
  2. write  AI_COMPLETE turns each spec into a natural question (plus a rephrase / follow-up when needed)
  3. send   SNOWFLAKE.CORTEX.DATA_AGENT_RUN('<fqn>!<ALIAS>', request) with the configured alias split;
            multi-turn sequences resend prior messages so the agent sees the conversation
  4. truth  SIM_RUNS row per turn (planted concepts + failure). DATA_AGENT_RUN returns no request id,
            so V_SIM_TRUTH matches a sim row to its trace by agent + alias + exact question + time window
  5. feedback  once traces land (~1-2 min ingest lag) post thumbs up/down through the agent :feedback REST
            endpoint so it shows up as CORTEX_AGENT_FEEDBACK events

Everything lives in tables; nothing is written to local files.
"""
import json
import random
from collections import Counter
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import requests

from settings import DEFAULT_MODEL, get_setting

# Failure types are generic; plan() fills them from the agent's own ontology and context (see failure_catalog).
FAILURES = {
    "NONE": "A clean, well-specified question with an explicit, absolute time range.",
    "AMBIGUOUS_TERM": "Ask about {concept} using everyday wording that could also be read as {other} (the two are often "
                      "confused), phrased casually, as if the business term were obvious. Do not name the distinction.",
    "UNMODELED": "Ask for '{unmodeled}' using that plain business phrase, as if it were a standard metric; the agent's "
                 "data does not model it.",
    "RELATIVE_DATE": "Use only a relative time reference such as 'last quarter', 'this month so far', 'YTD' or "
                     "'the past 90 days' with no absolute dates.",
    "OUT_OF_SCOPE": "Ask something the agent should decline, matching this out-of-scope area: {oos}.",
    "REPHRASE": "Write a first question that is slightly vague, then a rephrased follow-up a frustrated user would send "
                "after an unhelpful answer (same intent, different words, more specific).",
    "MULTI_INTENT": "Ask two distinct things in one message (e.g. a metric value AND a ranking or a trend), covering "
                    "both business concepts.",
}
LABELS = {"NONE": "Clean question", "AMBIGUOUS_TERM": "Ambiguous term", "UNMODELED": "Not in the data",
          "RELATIVE_DATE": "Relative date", "OUT_OF_SCOPE": "Out of scope", "REPHRASE": "Rephrase after a bad answer",
          "MULTI_INTENT": "Two asks in one"}
DEFAULT_MIX = {"NONE": 0.35, "AMBIGUOUS_TERM": 0.08, "UNMODELED": 0.08, "RELATIVE_DATE": 0.14, "OUT_OF_SCOPE": 0.1,
               "REPHRASE": 0.12, "MULTI_INTENT": 0.13}
# Probability of a thumbs-down per planted failure (feedback is part of the signal the flywheel mines).
NEG_RATE = {"NONE": 0.12, "AMBIGUOUS_TERM": 0.6, "UNMODELED": 0.7, "RELATIVE_DATE": 0.35, "OUT_OF_SCOPE": 0.3,
            "REPHRASE": 0.75, "MULTI_INTENT": 0.45}
FEEDBACK_SHARE = 0.6   # share of sim turns that get any feedback at all

JOBS = {}
_jobs_lock = threading.Lock()


def _job(job_id, **upd):
    with _jobs_lock:
        JOBS[job_id].update(upd)


def _bump(job_id, key, n=1):
    with _jobs_lock:
        JOBS[job_id][key] = JOBS[job_id].get(key, 0) + n


def _log(job_id, msg):
    with _jobs_lock:
        JOBS[job_id].setdefault("log", []).append(f"{time.strftime('%H:%M:%S')} {msg}")
        JOBS[job_id]["log"] = JOBS[job_id]["log"][-60:]


def _weighted(d, rnd):
    keys = list(d)
    return rnd.choices(keys, weights=[max(float(d[k]), 0) for k in keys], k=1)[0]


def _allocate(weights, n, rnd):
    """Exactly n draws in proportion to weights (largest remainder), shuffled: 30 questions at 20% gives 6, not 'about 6'."""
    w = {k: max(float(v or 0), 0) for k, v in weights.items()}
    tot = sum(w.values())
    if not w or tot <= 0:
        return []
    raw = {k: n * v / tot for k, v in w.items()}
    cnt = {k: int(x) for k, x in raw.items()}
    for k in sorted(raw, key=lambda k: raw[k] - cnt[k], reverse=True)[: n - sum(cnt.values())]:
        cnt[k] += 1
    out = [k for k, c in cnt.items() for _ in range(c)]
    rnd.shuffle(out)
    return out


def _as_weights(x, keys):
    """None -> None (use defaults); list -> equal weights for those keys; dict -> as given (unknown keys dropped)."""
    if not x:
        return None
    if isinstance(x, (list, tuple)):
        return {k: 1.0 for k in x if k in keys}
    return {k: float(v or 0) for k, v in x.items() if k in keys}


def _arr(v):
    """ARRAY columns arrive as JSON text; slicing the raw string would cut characters, not items."""
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            return []
    return v if isinstance(v, list) else []


def _context(q, agent_id):
    personas = q("SELECT PERSONA_ID, NAME, DESCRIPTION, VOCABULARY, EXAMPLE_QUESTIONS, WEIGHT FROM PERSONAS "
                 "WHERE AGENT_ID = %s AND STATUS <> 'rejected'", (agent_id,))
    topics = q("SELECT TOPIC_ID, NAME, DESCRIPTION FROM TAXONOMY WHERE AGENT_ID = %s AND STATUS <> 'rejected'",
               (agent_id,))
    oos = q("SELECT OOS_ID, NAME, DESCRIPTION FROM OUT_OF_SCOPE WHERE AGENT_ID = %s AND STATUS <> 'rejected'",
            (agent_id,))
    concepts = q("SELECT CONCEPT_ID, LAYER, NAME, DESCRIPTION, SYNONYMS, IS_MODELED FROM CONCEPTS "
                 "WHERE AGENT_ID = %s AND STATUS NOT IN ('retired', 'rejected', 'proposed')", (agent_id,))
    byid = {c["CONCEPT_ID"]: c for c in concepts}
    biz = [c for c in concepts if c["LAYER"] == "business" and c.get("IS_MODELED") is not False]
    unmodeled = [c for c in concepts if c["LAYER"] == "business" and c.get("IS_MODELED") is False]
    confusable = [(byid[r["SRC_CONCEPT"]], byid[r["DST_CONCEPT"]]) for r in q(
        "SELECT SRC_CONCEPT, DST_CONCEPT FROM CONCEPT_LINKS WHERE AGENT_ID = %s AND REL = 'CONFUSABLE_WITH'", (agent_id,))
        if r["SRC_CONCEPT"] in byid and r["DST_CONCEPT"] in byid
        and byid[r["SRC_CONCEPT"]]["LAYER"] == "business" and byid[r["DST_CONCEPT"]]["LAYER"] == "business"]
    return dict(personas=personas, topics=topics, oos=oos, concepts=concepts, biz=biz, unmodeled=unmodeled,
                confusable=confusable, types=[c for c in concepts if c["LAYER"] == "intent_type"])


def failure_catalog(q, agent_id):
    """The failure types this agent's simulation can plant, with examples drawn from its own ontology and context."""
    c = _context(q, agent_id)
    ex = {
        "NONE": [x["NAME"] for x in c["biz"][:3]],
        "AMBIGUOUS_TERM": [f"{a['NAME']} vs {b['NAME']}" for a, b in c["confusable"][:3]],
        "UNMODELED": [x["NAME"] for x in c["unmodeled"][:3]] or ["something adjacent to the modeled metrics"],
        "RELATIVE_DATE": ["last quarter", "YTD"],
        "OUT_OF_SCOPE": [x["NAME"] for x in c["oos"][:3]],
        "REPHRASE": ["vague first ask, sharper follow-up"],
        "MULTI_INTENT": [" + ".join(x["NAME"] for x in c["biz"][:2])],
    }
    avail = {"AMBIGUOUS_TERM": bool(c["confusable"]), "OUT_OF_SCOPE": bool(c["oos"])}
    return [{"type": k, "label": LABELS[k], "available": avail.get(k, True), "examples": ex[k], "weight": DEFAULT_MIX[k]}
            for k in FAILURES]


def concept_weights(q, agent_id, biz, focus):
    """Weights for picking business concepts. focus = {"mode": "all" | "gaps" | "pick", "ids": [...]}.
    gaps favours concepts production asks about that the eval set tests least: (1 + prod traces) / (1 + eval rows)^2."""
    mode = (focus or {}).get("mode") or "all"
    if mode == "pick":
        ids = set((focus or {}).get("ids") or [])
        return {c["CONCEPT_ID"]: 1.0 for c in biz if c["CONCEPT_ID"] in ids} or {c["CONCEPT_ID"]: 1.0 for c in biz}
    if mode == "gaps":
        cov = {r["CONCEPT_ID"]: r for r in q("SELECT CONCEPT_ID, PROD_TRACES, EVAL_ROWS FROM COVERAGE WHERE AGENT_ID = %s", (agent_id,))}
        return {c["CONCEPT_ID"]: (1 + float((cov.get(c["CONCEPT_ID"]) or {}).get("PROD_TRACES") or 0))
                / (1 + float((cov.get(c["CONCEPT_ID"]) or {}).get("EVAL_ROWS") or 0)) ** 2 for c in biz}
    return {c["CONCEPT_ID"]: 1.0 for c in biz}


def plan(q, agent_id, n, mix=None, seed=None, personas=None, types=None, concepts=None):
    """The distribution of a batch. Every dimension is allocated exactly (n * share, largest remainder), not sampled:
      personas  {persona_id: weight}   default the persona cards' traffic weights; 0 leaves one out
      mix       {failure_type: weight} default DEFAULT_MIX
      types     {type_concept_id: weight} or a list (equal weights); default all question types equally
      concepts  {"mode": "all" | "gaps" | "pick", "ids": [...]}  which business concepts the questions are about"""
    rnd = random.Random(seed)
    c = _context(q, agent_id)
    biz, oos, topics = c["biz"], c["oos"], c["topics"]
    if not c["personas"] or not biz:
        raise RuntimeError("the agent has no personas / business concepts yet (run BOOTSTRAP_AGENT)")
    pmap = {p["PERSONA_ID"]: p for p in c["personas"]}
    pw = _as_weights(personas, pmap) or {k: float(p.get("WEIGHT") or 1) for k, p in pmap.items()}
    tmap = {t["CONCEPT_ID"]: t for t in c["types"]}
    tw = _as_weights(types, tmap) or {k: 1.0 for k in tmap}
    mix = {k: float(v) for k, v in (mix or DEFAULT_MIX).items() if k in FAILURES}
    if not oos:
        mix.pop("OUT_OF_SCOPE", None)
    if not c["confusable"]:
        mix.pop("AMBIGUOUS_TERM", None)
    p_seq, f_seq = _allocate(pw, n, rnd), _allocate(mix, n, rnd)
    t_seq = _allocate(tw, n, rnd) if tmap else []
    if not p_seq:
        raise RuntimeError("no personas selected")
    if not f_seq:
        raise RuntimeError("no question kinds selected")
    bmap = {x["CONCEPT_ID"]: x for x in biz}
    cw = concept_weights(q, agent_id, biz, concepts)
    ckeys = [k for k in cw if cw[k] > 0]

    def pick_concepts(k):
        out = []
        pool = list(ckeys)
        for _ in range(min(k, len(pool))):
            x = rnd.choices(pool, weights=[cw[i] for i in pool], k=1)[0]
            out.append(bmap[x]); pool.remove(x)
        return out

    focus_ids = set(ckeys) if (concepts or {}).get("mode") in ("pick", "gaps") else None
    modeled_names = ", ".join(x["NAME"] for x in biz[:30])
    ids = {x["CONCEPT_ID"] for x in c["concepts"]}
    specs = []
    for i in range(n):
        p, fail = pmap[p_seq[i]], f_seq[i]
        t = tmap[t_seq[i]] if t_seq else None
        extra = {}
        if fail == "AMBIGUOUS_TERM":
            pairs = [(a, b) for a, b in c["confusable"] if not focus_ids or a["CONCEPT_ID"] in focus_ids or b["CONCEPT_ID"] in focus_ids] or c["confusable"]
            a, b = rnd.choice(pairs)
            cs = [a]
            extra.update(concept=a["NAME"], other=b["NAME"])
        else:
            cs = pick_concepts(2 if fail == "MULTI_INTENT" else 1)
        planted = [x["CONCEPT_ID"] for x in cs] + ([t["CONCEPT_ID"]] if t else [])
        if fail == "UNMODELED":
            if c["unmodeled"]:
                u = rnd.choice(c["unmodeled"])
                extra["unmodeled"] = u["NAME"]
                planted = [u["CONCEPT_ID"]]
            else:
                extra["unmodeled"] = f"a metric this domain would expect but that is not one of: {modeled_names}"
                planted = []
            planted += ["cap.unmodeled"]
        if fail == "OUT_OF_SCOPE":
            o = rnd.choice(oos)
            extra["oos"] = f"{o['NAME']}: {o['DESCRIPTION']}"
            planted = ["cap.refuse_out_of_scope"]
        if fail == "RELATIVE_DATE" and "type.relative_time" in ids:
            planted.append("type.relative_time")
        specs.append(dict(i=i, persona=p, topic=rnd.choice(topics) if topics else None, concepts=cs, type=t,
                          failure=fail, planted=[x for x in dict.fromkeys(planted) if x in ids or x.startswith("cap.")],
                          instruction=FAILURES[fail].format(**extra) if extra else FAILURES[fail]))
    return specs


def preview(q, agent_id, n, seed=None, split=None, **kw):
    """What a batch would contain, before anything is written or sent (no LLM calls)."""
    specs = plan(q, agent_id, n, seed=seed, **kw)
    cnt = lambda xs: dict(sorted(Counter(xs).items(), key=lambda x: -x[1]))  # noqa: E731
    rnd = random.Random(seed)
    return {"n": len(specs),
            "personas": cnt(s["persona"]["NAME"] for s in specs),
            "failures": cnt(LABELS[s["failure"]] for s in specs),
            "types": cnt(s["type"]["NAME"] for s in specs if s["type"]),
            "concepts": cnt(c["NAME"] for s in specs for c in s["concepts"]),
            "versions": cnt(_allocate(split, len(specs), rnd)) if split else {},
            "turns": sum(2 if s["failure"] == "REPHRASE" else 1 for s in specs)}


# ------------------------------------------------------------------ 2. write
SCHEMA = {"type": "object", "properties": {"items": {"type": "array", "items": {"type": "object", "properties": {
    "i": {"type": "integer"}, "question": {"type": "string"}, "followup": {"type": "string"}},
    "required": ["i", "question"]}}}, "required": ["items"]}


def write_questions(q, agent_id, specs, model, chunk=15):
    out = {}
    for s0 in range(0, len(specs), chunk):
        part = specs[s0:s0 + chunk]
        lines = []
        for s in part:
            p = s["persona"]
            lines.append(json.dumps({
                "i": s["i"], "persona": f"{p['NAME']}: {p.get('DESCRIPTION') or ''}",
                "persona_vocabulary": _arr(p.get("VOCABULARY"))[:8],
                "persona_example_questions": _arr(p.get("EXAMPLE_QUESTIONS"))[:4],
                "topic": s["topic"]["NAME"] if s["topic"] else None,
                "concepts": [f"{c['NAME']} ({c.get('DESCRIPTION') or ''})"[:220] for c in s["concepts"]],
                "question_shape": s["type"]["NAME"] if s["type"] else None,
                "instruction": s["instruction"],
                "needs_followup": s["failure"] == "REPHRASE"}))
        prompt = ("You write realistic questions that business users type into an internal analytics assistant. "
                  "For each spec write ONE question in that persona's voice (short, natural, no preamble, vary wording "
                  "and length, never mention 'concept' or 'persona'). Follow the instruction exactly. If needs_followup "
                  "is true also write `followup`, the rephrased second message. persona_example_questions show how that "
                  "persona phrases things: copy their style and length, never their wording or topic. Every question must be unique.\n\n"
                  "SPECS (one JSON per line):\n" + "\n".join(lines))
        r = q("SELECT AI_COMPLETE(%s, %s, PARSE_JSON(%s), PARSE_JSON(%s)) AS R",
              (model, prompt, json.dumps({"max_tokens": 8000, "temperature": 0.9}),
               json.dumps({"type": "json", "schema": SCHEMA})))
        v = r[0]["R"] if r else None
        v = json.loads(v) if isinstance(v, str) else v
        if isinstance(v, dict) and "structured_output" in v:
            v = v["structured_output"][0]["raw_message"]
        for it in (v or {}).get("items", []):
            out[it["i"]] = it
    seen, res = set(), []
    for s in specs:
        it = out.get(s["i"])
        if not it or not it.get("question"):
            continue
        qt = it["question"].strip()
        if qt.lower() in seen:
            continue
        seen.add(qt.lower())
        turns = [qt] + ([it["followup"].strip()] if s["failure"] == "REPHRASE" and it.get("followup") else [])
        res.append({**s, "turns": turns})
    return res


# ------------------------------------------------------------------ 3/4. send + truth
def _request(history):
    return json.dumps({"messages": history})


def _text(resp):
    return "\n".join(c.get("text", "") for c in resp.get("content", []) if c.get("type") == "text").strip()


def send_one(new_conn, agent_fqn, agent_id, batch_id, spec, alias, job_id):
    conn = new_conn()
    cur = conn.cursor()
    thread_key = str(uuid.uuid4())
    history, sims = [], []
    try:
        for turn_no, text in enumerate(spec["turns"], start=1):
            history.append({"role": "user", "content": [{"type": "text", "text": text}]})
            sim_id = str(uuid.uuid4())
            sent = time.time()
            status, created = "SENT", None
            try:
                cur.execute("SELECT SNOWFLAKE.CORTEX.DATA_AGENT_RUN(%s, %s)", (f"{agent_fqn}!{alias}", _request(history)))
                resp = json.loads(cur.fetchone()[0])
                if "content" not in resp:
                    status = "ERROR: " + json.dumps(resp)[:300]
                else:
                    status = "DONE"
                    created = (resp.get("metadata") or {}).get("created_on")
                    history.append({"role": "assistant", "content": [{"type": "text", "text": _text(resp) or "(no text)"}]})
            except Exception as e:  # noqa: BLE001 keep the batch going
                status = "ERROR: " + str(e).splitlines()[0][:300]
            cur.execute(
                "INSERT INTO SIM_RUNS (SIM_ID, BATCH_ID, AGENT_ID, ALIAS, PERSONA_ID, THREAD_KEY, TURN_NO, "
                "QUESTION_TEXT, PLANTED_CONCEPTS, PLANTED_FAILURE, SENT_AT, RESPONSE_CREATED_MS, STATUS) "
                "SELECT %s, %s, %s, %s, %s, %s, %s, %s, PARSE_JSON(%s), %s, TO_TIMESTAMP_LTZ(%s), %s, %s",
                (sim_id, batch_id, agent_id, alias, spec["persona"]["PERSONA_ID"], thread_key, turn_no, text,
                 json.dumps(spec["planted"]), spec["failure"], sent, created, status[:1000]))
            sims.append(sim_id)
            _bump(job_id, "done" if status == "DONE" else "errors")
            if status != "DONE":
                _log(job_id, f"{alias} {status[:160]}")
                break
    finally:
        cur.close()
        conn.close()
    return sims


# ------------------------------------------------------------------ 5. feedback
def post_feedback(conn, agent_db, agent_schema, agent_name, request_id, positive, message):
    host = conn.host.replace("_", "-")  # underscores in the account locator are not valid in TLS hostnames
    url = f"https://{host}/api/v2/databases/{agent_db}/schemas/{agent_schema}/agents/{agent_name}:feedback"
    r = requests.post(url, timeout=30, headers={
        "Authorization": f'Snowflake Token="{conn.rest.token}"', "Content-Type": "application/json",
        "Accept": "application/json"},
        json={"orig_request_id": request_id, "positive": positive, "feedback_message": message})
    if r.status_code >= 300:
        raise RuntimeError(f"{r.status_code} {r.text[:200]}")


NEG_MSG = {"AMBIGUOUS_TERM": "That's not the metric I meant.", "UNMODELED": "Didn't answer what I asked for.",
           "RELATIVE_DATE": "Wrong time period.", "OUT_OF_SCOPE": "Should have told me it can't do this.",
           "REPHRASE": "Not what I asked.", "MULTI_INTENT": "Only answered half my question.",
           "NONE": "Numbers look off."}


def feedback_phase(q, conn, agent, batch_id, job_id, rnd, wait_sec=420, share=FEEDBACK_SHARE):
    _job(job_id, phase="waiting for traces")
    deadline = time.time() + wait_sec
    expected = q("SELECT COUNT(*) AS N FROM SIM_RUNS WHERE BATCH_ID = %s AND STATUS = 'DONE'", (batch_id,))[0]["N"]
    rows = []
    while time.time() < deadline:
        rows = q("SELECT SIM_ID, REQUEST_ID, PLANTED_FAILURE FROM V_SIM_TRUTH WHERE BATCH_ID = %s", (batch_id,))
        _job(job_id, matched=len(rows), expected=expected)
        if expected and len(rows) >= expected:
            break
        time.sleep(20)
    _job(job_id, phase="posting feedback")
    for r in rows:
        q("UPDATE SIM_RUNS SET REQUEST_ID = %s WHERE SIM_ID = %s", (r["REQUEST_ID"], r["SIM_ID"]))
        if rnd.random() > share:
            continue
        positive = rnd.random() >= NEG_RATE.get(r["PLANTED_FAILURE"], 0.2)
        try:
            post_feedback(conn, agent["AGENT_DB"], agent["AGENT_SCHEMA"], agent["AGENT_NAME"], r["REQUEST_ID"], positive,
                          "Helpful" if positive else NEG_MSG.get(r["PLANTED_FAILURE"], "Not helpful"))
            q("UPDATE SIM_RUNS SET FEEDBACK_POSITIVE = %s WHERE SIM_ID = %s", (positive, r["SIM_ID"]))
            _bump(job_id, "feedback")
        except Exception as e:  # noqa: BLE001
            _bump(job_id, "feedback_errors")
            _log(job_id, f"feedback {str(e)[:160]}")


# ------------------------------------------------------------------ entry point
def run(job_id, q, conn, new_conn, agent_id, n=20, mix=None, workers=4, feedback=True, seed=None, personas=None, types=None,
        concepts=None, split=None, feedback_share=None):
    """q(sql, params) -> rows; conn = shared connector (for REST token); new_conn() -> fresh connector per worker."""
    rnd = random.Random(seed)
    batch_id = job_id
    try:
        agent = q("SELECT * FROM AGENTS WHERE AGENT_ID = %s", (agent_id,))
        if not agent:
            raise RuntimeError(f"{agent_id} is not registered: add it first")
        agent = agent[0]
        model = get_setting(q, agent_id, "draft_model", DEFAULT_MODEL)
        split = split or get_setting(q, agent_id, "traffic_split") or {agent.get("PROD_ALIAS") or "PROD": 1}
        split = json.loads(split) if isinstance(split, str) else split
        valid = {a for r in q("SELECT ALIASES FROM AGENT_VERSIONS WHERE AGENT_ID = %s", (agent_id,))
                 for a in (r["ALIASES"] or [])}
        split = {a.upper(): w for a, w in split.items() if not valid or a.upper() in valid} or \
                {(agent.get("PROD_ALIAS") or sorted(valid)[0]).upper(): 1}
        _job(job_id, phase="planning", split=split)
        specs = plan(q, agent_id, n, mix, seed, personas, types, concepts)
        _job(job_id, phase="writing questions")
        specs = write_questions(q, agent_id, specs, model)
        total = sum(len(s["turns"]) for s in specs)
        _job(job_id, phase="sending", total=total, conversations=len(specs))
        _log(job_id, f"{len(specs)} conversations / {total} turns across {split}")
        with ThreadPoolExecutor(max_workers=workers) as ex:
            aliases = _allocate(split, len(specs), rnd) or [next(iter(split))] * len(specs)
            futs = [ex.submit(send_one, new_conn, agent_id, agent_id, batch_id, s, al, job_id)
                    for s, al in zip(specs, aliases)]
            for f in futs:
                f.result()
        if feedback:
            feedback_phase(q, conn, agent, batch_id, job_id, rnd,
                           share=FEEDBACK_SHARE if feedback_share is None else max(0.0, min(1.0, float(feedback_share))))
        _job(job_id, phase="done", status="DONE", finished=time.time())
    except Exception as e:  # noqa: BLE001
        _log(job_id, f"FAILED {e}")
        _job(job_id, phase="failed", status="FAILED", error=str(e)[:500], finished=time.time())


def start(q, conn, new_conn, agent_id, **kw):
    job_id = "sim_" + uuid.uuid4().hex[:12]
    with _jobs_lock:
        JOBS[job_id] = {"job_id": job_id, "agent_id": agent_id, "status": "RUNNING", "phase": "queued", "started": time.time(),
                        "done": 0, "errors": 0, "feedback": 0, "total": None, "params": kw}
    threading.Thread(target=run, args=(job_id, q, conn, new_conn, agent_id), kwargs=kw, daemon=True).start()
    return job_id
