"""Shared by the API modules: config (env.yaml / env vars), the Snowflake connection, query helpers, the agent
parameter, background jobs and the trace scope. One instance of each piece of state (JOBS, caches) lives here."""
import json
import os
import re
import sys
import threading
import time
import uuid
from datetime import date, datetime
from decimal import Decimal

import snowflake.connector
import yaml
from fastapi import HTTPException

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import settings  # noqa: E402

# Config: config/env.yaml (copy config/env.example.yaml) when present, overridden by environment variables:
# FLYWHEEL_ENV (path to the yaml), FLYWHEEL_DB (required), FLYWHEEL_SCHEMA, FLYWHEEL_WAREHOUSE, FLYWHEEL_ROLE, FLYWHEEL_AGENT, SNOWFLAKE_CONNECTION.
# In Snowflake App Runtime there is no yaml and no named connection: the service token is used (see new_conn).
_env_path = os.environ.get("FLYWHEEL_ENV") or os.path.join(HERE, "..", "config", "env.yaml")
ENV = (yaml.safe_load(open(_env_path)) or {}) if os.path.exists(_env_path) else {}
for _k, _var in (("flywheel_db", "FLYWHEEL_DB"), ("flywheel_schema", "FLYWHEEL_SCHEMA"), ("warehouse", "FLYWHEEL_WAREHOUSE"), ("role", "FLYWHEEL_ROLE"),
                 ("agent", "FLYWHEEL_AGENT"), ("connection", "SNOWFLAKE_CONNECTION")):
    if os.environ.get(_var):
        ENV[_k] = os.environ[_var]
# An install is one flywheel schema inside the agents' database: every flywheel object lives in FW = DB.SCHEMA.
if not ENV.get("flywheel_db"):
    sys.exit("FLYWHEEL_DB is not set: set `flywheel_db` in config/env.yaml or FLYWHEEL_DB to the database that holds "
             "the agents and the flywheel schema")
DB = ENV["flywheel_db"].upper()
SCHEMA = (ENV.get("flywheel_schema") or "FLYWHEEL").upper()
FW = f"{DB}.{SCHEMA}"
TOKEN_FILE = "/snowflake/session/token"            # Snowflake App Runtime / SPCS service identity (owner's rights)
IN_SNOWFLAKE = os.path.isfile(TOKEN_FILE) and bool(os.environ.get("SNOWFLAKE_ACCOUNT"))
CONN_NAME = ENV.get("connection")
if not CONN_NAME and not IN_SNOWFLAKE:
    sys.exit("No Snowflake connection: set `connection` in config/env.yaml or SNOWFLAKE_CONNECTION")
_ENV_AGENT = (ENV.get("agent") or "").upper() or None
_local = threading.local()


def new_conn():
    common = dict(warehouse=ENV.get("warehouse", "FLYWHEEL_WH"), database=DB, schema=SCHEMA, client_session_keep_alive=True)
    if IN_SNOWFLAKE:   # the app's service identity; the connector re-reads the token file, so rotation is picked up
        params = {"authenticator": "oauth", "account": os.environ["SNOWFLAKE_ACCOUNT"], "token_file_path": TOKEN_FILE}
        params.update({k: os.environ[v] for k, v in (("host", "SNOWFLAKE_HOST"), ("protocol", "SNOWFLAKE_PROTOCOL"),
                                                     ("port", "SNOWFLAKE_PORT")) if os.environ.get(v)})
        if ENV.get("role"):
            params["role"] = ENV["role"]
        return snowflake.connector.connect(**params, **common)
    return snowflake.connector.connect(connection_name=CONN_NAME, role=ENV.get("role"), **common)


import coco  # noqa: E402
coco.connect = new_conn   # the cloud Cortex Code backend runs SNOWFLAKE.CORTEX.AGENT_RUN on the app's own connection


def conn():
    c = getattr(_local, "conn", None)
    if c is None or c.is_closed():
        c = _local.conn = new_conn()
    return c


def _clean(v):
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    if isinstance(v, str) and v[:1] in "[{":
        try:
            return json.loads(v)
        except ValueError:
            return v
    return v


import contextvars  # noqa: E402
PROFILE_ROWS = contextvars.ContextVar("profile_rows", default=None)   # per-request query timings (FLYWHEEL_PROFILE=1)
REQ_MEMO = contextvars.ContextVar("req_memo", default=None)   # per-request memo of read helpers (see per_request)


def per_request(fn):
    """Memoize a read helper for the length of one HTTP request: pages call eval_set_status, prod_alias etc. several
    times per load. Each request starts empty, so writes are always seen by the next request. Results are deep-copied
    because callers decorate the dicts they get back."""
    import copy, functools

    @functools.wraps(fn)
    def wrap(*args, **kw):
        memo = REQ_MEMO.get()
        if memo is None:
            return fn(*args, **kw)
        frz = lambda v: tuple(v) if isinstance(v, (list, set)) else v  # noqa: E731  (alias lists)
        key = (fn.__name__, tuple(frz(v) for v in args), tuple(sorted((k, frz(v)) for k, v in kw.items())))
        try:
            hash(key)
        except TypeError:
            return fn(*args, **kw)
        if key not in memo:
            memo[key] = fn(*args, **kw)
        return copy.deepcopy(memo[key])
    return wrap


def q(sql, params=None):
    cur = conn().cursor()
    t0 = time.time()
    try:
        cur.execute(sql, params or ())
        log = PROFILE_ROWS.get()
        if log is not None:
            log.append((time.time() - t0, " ".join(sql.split())[:140], hash((sql, str(params)))))
        if not cur.description:
            return []
        cols = [c[0] for c in cur.description]
        return [{c: _clean(v) for c, v in zip(cols, row)} for row in cur.fetchall()]
    finally:
        cur.close()


MISSING = re.compile(r"does not exist or not authorized|invalid identifier|Unknown function", re.I)


def qs(sql, params=None):
    """Like q() but returns [] when a derived object does not exist yet (steps build in parallel)."""
    try:
        return q(sql, params)
    except snowflake.connector.errors.ProgrammingError as e:
        if MISSING.search(str(e)):
            return []
        raise


def q1(sql, params=None):
    r = qs(sql, params)
    return r[0] if r else {}


def setting(a, key, default=None, table="V_SETTINGS"):
    """One CONFIG setting for agent a (V_SETTINGS: the agent's row overrides '*'); default when unset."""
    return settings.get_setting(qs, a, key, default, db=FW, table=table)


def exists(fqn_in_db):
    """True if OBJECT (or a legacy SCHEMA.OBJECT; the schema part is ignored) exists in the flywheel schema."""
    o = fqn_in_db.upper().split(".")[-1]
    return bool(qs(f"SELECT 1 FROM {DB}.INFORMATION_SCHEMA.TABLES WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s", (SCHEMA, o)))


def procs(schema=None):
    """Procedures in the flywheel schema. `schema` is the old per-area schema name, kept for callers; ignored."""
    return qs(f"SELECT PROCEDURE_NAME, ARGUMENT_SIGNATURE FROM {DB}.INFORMATION_SCHEMA.PROCEDURES "
              f"WHERE PROCEDURE_SCHEMA = %s ORDER BY PROCEDURE_NAME", (SCHEMA,))


def call_if_exists(schema, names, *args):
    have = {p["PROCEDURE_NAME"] for p in procs(schema)}
    for n in names:
        if n in have:
            ph = ", ".join(["%s"] * len(args))
            return q(f"CALL {FW}.{n}({ph})", args)
    return None


AGENT_FQN = re.compile(r"^[A-Z0-9_$]+\.[A-Z0-9_$]+\.[A-Z0-9_$]+$")


@per_request
def default_agent():
    """The env.yaml agent when it is registered, else the first registered agent, else None (fresh install)."""
    ids = [r["AGENT_ID"] for r in qs(f"SELECT AGENT_ID FROM {FW}.AGENTS ORDER BY BOOTSTRAPPED_AT NULLS LAST, AGENT_ID")]
    return _ENV_AGENT if _ENV_AGENT in ids else (ids[0] if ids else _ENV_AGENT)


def A(agent):
    """The agent a request is about, as DB.SCHEMA.NAME. Validated here because a few statements (ALTER AGENT, DESCRIBE)
    cannot bind the name as a parameter."""
    a = (agent or default_agent() or "").strip().upper()
    if not a:
        raise HTTPException(404, "no agent yet: add one (Add agent)")
    if not AGENT_FQN.match(a):
        raise HTTPException(400, "agent must be DATABASE.SCHEMA.AGENT_NAME")
    if a not in registered_agents():
        registered_agents.cache_clear()          # just onboarded on another worker / request: re-read once
        if a not in registered_agents():
            raise HTTPException(404, f"agent {a} is not registered in this install ({FW}): add it first (Add agent)")
    return a


_REG = {"t": 0.0, "ids": frozenset()}
_REG_TTL_S = 30


def registered_agents():
    """AGENT_IDs in {FW}.AGENTS, cached for a few seconds (A() runs on every request)."""
    if time.time() - _REG["t"] > _REG_TTL_S:
        _REG["ids"] = frozenset(r["AGENT_ID"] for r in qs(f"SELECT AGENT_ID FROM {FW}.AGENTS"))
        _REG["t"] = time.time()
    return _REG["ids"]


registered_agents.cache_clear = lambda: _REG.update(t=0.0)


def in_scope_error(fqn, scope):
    """Why fqn (DB.SCHEMA.NAME, upper) is outside the install's scope, or None. Mirrors {FW}.IN_SCOPE."""
    d, s, _ = fqn.split(".")
    if d != (scope.get("db") or DB).upper():
        return f"{fqn} is not in database {DB}: this install covers agents in {scope_label(scope)} only"
    if scope.get("schema") and s != scope["schema"].upper():
        return f"{fqn} is not in schema {scope['schema'].upper()}: this install covers agents in {scope_label(scope)} only"
    return None


def scope_label(scope):
    return ".".join(x.upper() for x in ((scope.get("db") or DB), scope.get("schema")) if x)


def install_scope():
    """{db, schema} the install covers, from {FW}.SCOPE(); {db, schema: None} when it cannot be read."""
    try:
        r = q(f"SELECT {FW}.SCOPE() AS SCOPE")
        v = next(iter(r[0].values())) if r else None
        v = json.loads(v) if isinstance(v, str) else (v or {})
        return {"db": (v.get("db") or DB).upper(), "schema": (v.get("schema") or None) and v["schema"].upper()}
    except Exception:  # noqa: BLE001  (old layout / not deployed yet)
        return {"db": DB, "schema": None}


JOBS = {}


JOBS_LOCK = threading.Lock()
JOBS_KEEP_S = 6 * 3600   # finished jobs are kept this long so pages can still read their result


def friendly(e):
    """Short message for the UI; the full error goes to the server log. Snowflake errors keep their code and first line."""
    msg = str(e).strip()
    if "390422" in msg or "is not allowed to access Snowflake" in msg:
        return "Snowflake refused the connection from this network (IP not allowed by the account's network policy)."
    if "390114" in msg or "Authentication token has expired" in msg:
        return "The Snowflake session expired. Retry; the server reconnects on its own."
    first = msg.splitlines()[0] if msg else type(e).__name__
    return first[:300]


def background(kind, fn, **meta):
    jid = f"{kind}_{uuid.uuid4().hex[:10]}"
    job = {"job_id": jid, "kind": kind, "status": "RUNNING", "started": time.time(), "log": [], **meta}
    with JOBS_LOCK:
        now = time.time()
        for k in [k for k, j in JOBS.items() if j.get("finished") and now - j["finished"] > JOBS_KEEP_S]:
            del JOBS[k]
        JOBS[jid] = job

    def run():
        try:
            job["result"] = fn(job)
            job["status"] = "DONE"
        except Exception as e:  # noqa: BLE001
            import traceback
            print(f"job {jid} failed:\n{traceback.format_exc()}", flush=True)
            job.update(status="FAILED", error=friendly(e))
        job["finished"] = time.time()

    threading.Thread(target=run, daemon=True).start()
    return job


SCOPES = ("all", "eval", "eval_set")


@per_request
def trace_scope(a):
    """Which traces V_EVENTS lets through for this agent (settings trace_scope / trace_since)."""
    r = settings.get_settings(qs, a, ["trace_scope", "trace_since"], db=FW)
    return {"scope": r.get("trace_scope") or "all", "since": r.get("trace_since")}


def jv(v):
    return json.loads(v) if isinstance(v, str) else v


class Routes:
    """A route module's endpoints, added to the app by register(app) in definition order (exactly as @app.get / @app.post
    would), so the app keeps one flat route list and FastAPI matches in the same order as before the split."""

    def __init__(self):
        self.defs = []

    def _add(self, method, path):
        def deco(fn):
            self.defs.append((method, path, fn))
            return fn
        return deco

    def get(self, path):
        return self._add("get", path)

    def post(self, path):
        return self._add("post", path)

    def delete(self, path):
        return self._add("delete", path)

    def register(self, app):
        for method, path, fn in self.defs:
            getattr(app, method)(path)(fn)
