"""Agent Intent Flywheel - API backend (FastAPI).

Run:  python3 app/server.py     (API on :8788 and the built React app from app/web/dist)
Dev:  cd app/web && npm run dev (Vite on :5173, proxies /api)

Connection, role, warehouse and flywheel DB come from config/env.yaml. Every endpoint takes `?agent=<FQN>`
(defaults to env.yaml `agent`). Reads OBS views (system of record = SNOWFLAKE.LOCAL.AI_OBSERVABILITY_EVENTS) and the
derived tables; missing derived objects return empty results so the app works while later steps are still deploying.
"""
import os
import sys
import threading
import time

import snowflake.connector
from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import coco  # noqa: E402
from common import (  # noqa: E402
    A, CONN_NAME, DB, FW, IN_SNOWFLAKE, JOBS, PROFILE_ROWS, REQ_MEMO, background, conn, friendly, jv, new_conn, q, q1, qs, trace_scope)
from routes import agents, evalset, judges, ontology, personas, production, review, simulate, traces  # noqa: E402


app = FastAPI(title="Agent Intent Flywheel API")


@app.on_event("startup")
def _startup_check():
    """One line in the service log saying whether Snowflake is reachable, as whom, and how many agents are registered."""
    def run():
        try:
            c = new_conn()
            r = c.cursor().execute(f"SELECT CURRENT_USER(), CURRENT_ROLE(), CURRENT_DATABASE(), "
                                   f"(SELECT COUNT(*) FROM {FW}.AGENTS)").fetchone()
            print(f"flywheel startup: connected as {r[0]} role {r[1]} db {r[2]}; {r[3]} agent(s); "
                  f"auth {'service token' if IN_SNOWFLAKE else 'connection ' + str(CONN_NAME)}; Cortex Code {coco.backend()}", flush=True)
            c.close()
        except Exception as e:  # noqa: BLE001
            print(f"flywheel startup: Snowflake connection FAILED: {str(e).splitlines()[0][:300]}", flush=True)
    threading.Thread(target=run, daemon=True).start()
@app.exception_handler(snowflake.connector.errors.Error)
async def snowflake_error(request, e):
    # a Snowflake failure on a page read: short message for the UI, full error in the server log
    print(f"{request.url.path}: {e}", flush=True)
    return JSONResponse(status_code=502, content={"detail": friendly(e)})


@app.middleware("http")
async def request_memo(request, call_next):
    tok = REQ_MEMO.set({})
    try:
        return await call_next(request)
    finally:
        REQ_MEMO.reset(tok)


if os.environ.get("FLYWHEEL_PROFILE"):
    @app.middleware("http")
    async def profile(request, call_next):
        # sync endpoints run in a worker thread, so collect per thread via a shared list keyed on the request
        rows = []
        tok = PROFILE_ROWS.set(rows)
        t0 = time.time()
        try:
            return await call_next(request)
        finally:
            PROFILE_ROWS.reset(tok)
            if request.url.path.startswith("/api/") and rows:
                tot = sum(r[0] for r in rows)
                dup = len(rows) - len({r[2] for r in rows})
                print(f"PROFILE {request.url.path} {time.time() - t0:.1f}s wall, {len(rows)} queries ({dup} exact repeats), {tot:.1f}s in Snowflake", flush=True)
                import collections
                for sq, n in collections.Counter(r[1][:90] for r in rows).most_common(8):
                    print(f"PROFILE    x{n:<3} {sq}", flush=True)
                for d, sq, _ in sorted(rows, reverse=True)[:4]:
                    print(f"PROFILE    {d:5.2f}s {sq}", flush=True)

# The UI is served by this server (and proxied by Vite in dev), so no cross-origin access is allowed. Writes must also
# carry the X-Flywheel header: a page on another site cannot add it without a CORS preflight, which this server refuses,
# so it cannot trigger promote / rollback / teardown on a laptop running the app.
@app.middleware("http")
async def same_site_writes(request, call_next):
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.url.path.startswith("/api/") \
            and request.headers.get("x-flywheel") != "1":
        return JSONResponse(status_code=403, content={"detail": "writes must come from the Agent Flywheel UI (X-Flywheel header)"})
    return await call_next(request)


# ------------------------------------------------------------------ API routes (registration order = match order)
for _m in (agents, evalset, ontology, traces, judges, personas, production, review, simulate):
    _m.register(app)


# ------------------------------------------------------------------ Improve (Cortex Code) + Pareto lab
import types as _types  # noqa: E402
import evalconfig  # noqa: E402
import improve  # noqa: E402

# Flywheel judges as eval-run custom metrics (export, promotion, confidence intervals).
evalset.EVALCFG.update(evalconfig.register(app, _types.SimpleNamespace(
    DB=DB, FW=FW, A=A, q=q, q1=q1, qs=qs, jv=jv, prod_alias=evalset.prod_alias, trace_scope=trace_scope, pass_threshold=evalset.pass_threshold, agreement_stats=judges.agreement_stats,
    BUILTINS=judges.BUILTINS, background=background)))

improve.register(app, _types.SimpleNamespace(
    DB=DB, FW=FW, A=A, q=q, q1=q1, qs=qs, jv=jv, conn=conn, background=background, JOBS=JOBS, prod_alias=evalset.prod_alias, trace_scope=trace_scope,
    eval_set_status=evalset.eval_set_status, run_metrics=evalset.run_metrics, run_metrics_many=evalset.run_metrics_many, run_judge_gaps_many=evalset.run_judge_gaps_many, run_judge_gaps=evalset.run_judge_gaps, judge_eval_run=evalset.judge_eval_run,
    pass_threshold=evalset.pass_threshold, CONN_NAME=CONN_NAME, EVAL_JUDGING=evalset.EVAL_JUDGING, custom_metrics=evalset.custom_metrics_for))


# ------------------------------------------------------------------ static app
DIST = os.path.join(HERE, "web", "dist")
if os.path.isdir(DIST):
    app.mount("/assets", StaticFiles(directory=os.path.join(DIST, "assets")), name="assets")

    @app.get("/{path:path}")
    def spa(path: str):
        f = os.path.realpath(os.path.join(DIST, path))
        inside = f.startswith(os.path.realpath(DIST) + os.sep)   # no ../ out of the build folder
        return FileResponse(f if path and inside and os.path.isfile(f) else os.path.join(DIST, "index.html"))


if __name__ == "__main__":
    import uvicorn
    # HOST=0.0.0.0 in containers (Docker, Snowflake App Runtime); localhost only by default when run on a laptop
    uvicorn.run(app, host=os.environ.get("HOST", "0.0.0.0" if IN_SNOWFLAKE or os.path.exists("/.dockerenv") else "127.0.0.1"),
                port=int(os.environ.get("PORT", 9000)))
