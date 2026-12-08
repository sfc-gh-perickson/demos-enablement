"""Shared Snowflake helper for the agent intent flywheel.

Loads config/env.yaml, renders sql/*.sql.j2 templates with Jinja, and runs SQL through snowflake-connector-python
using a named connection from ~/.snowflake/connections.toml (or config.toml). Multi-statement scripts are split with the
connector's split_statements, which keeps $$-quoted procedure bodies (and their BEGIN ... END blocks) intact.

Template variables: db, fw (the flywheel schema; one install = one schema), wh, role, agent_fqn, agent_id, agent_db, agent_schema, agent_name.
"""
import io
import json
import re
import os
import sys
import time

import jinja2
import yaml
from snowflake.connector import DictCursor, connect
from snowflake.connector.util_text import split_statements

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SQL_DIR = os.path.join(ROOT, "sql")


def load_env(path=None):
    """The agent is optional (deploy.py --no-agent, then Add agent in the app); scripts that need one check SF.agent_fqn."""
    default = os.path.join(ROOT, "config", "env.yaml")
    if path is None and not os.path.exists(default) and os.environ.get("SNOWFLAKE_CONNECTION"):
        env = {}                            # e.g. the Docker image: configured by environment variables only
    else:
        with open(path or default) as f:
            env = yaml.safe_load(f) or {}
    # documented in config/env.example.yaml; the app reads the same variables
    if os.environ.get("SNOWFLAKE_CONNECTION"):
        env["connection"] = os.environ["SNOWFLAKE_CONNECTION"]
    for var, key in (("FLYWHEEL_DB", "flywheel_db"), ("FLYWHEEL_SCHEMA", "flywheel_schema"),
                     ("FLYWHEEL_WAREHOUSE", "warehouse"), ("FLYWHEEL_ROLE", "role")):
        if os.environ.get(var):
            env[key] = os.environ[var]
    # flywheel_db has no default: SF falls back to the agent's database, and errors when there is neither
    env["flywheel_schema"] = env.get("flywheel_schema") or "FLYWHEEL"
    env["warehouse"] = env.get("warehouse") or "FLYWHEEL_WH"
    return env


def split(sql):
    """Rendered script -> statements; $$ bodies stay whole. Empty statements (comment-only tails) are dropped."""
    return [st for st, _ in split_statements(io.StringIO(sql), remove_comments=True) if st.strip().rstrip(";").strip()]


# failures where the session is gone before the statement ran; reconnecting and retrying is safe
RETRYABLE = ("tokens invalid", "Session no longer exists", "Authentication token has expired")


def agent_parts(fqn):
    parts = [p.strip('"').upper() for p in fqn.split(".")]
    if len(parts) != 3:
        sys.exit(f"agent must be DB.SCHEMA.NAME, got {fqn!r}")
    return parts


class SF:
    def __init__(self, env, agent=None):
        self.env = dict(env)
        if agent:
            self.env["agent"] = agent
        self.connection = self.env.get("connection")
        self._conn = None                   # opened lazily: render-only commands never connect
        self.role = self.env.get("role")
        self.wh = self.env["warehouse"].upper()
        self.agent_db = self.agent_schema = self.agent_name = self.agent_fqn = ""
        if self.env.get("agent"):           # optional: `deploy.py --no-agent` builds the flywheel with no agent
            self.set_agent(self.env["agent"])
        # an install is one schema in the database where the agents live
        self.db = (self.env.get("flywheel_db") or self.agent_db or "").strip('"').upper()
        if not self.db:
            sys.exit("set flywheel_db (FLYWHEEL_DB / --db) or give an agent: the install lives in the agent's database")
        self.fw = (self.env.get("flywheel_schema") or "FLYWHEEL").strip('"').upper()
        self.scope_schema = (self.env.get("scope_schema") or "").strip('"').upper()
        for v in (self.db, self.fw, self.scope_schema):
            if v and not re.match(r"^[A-Za-z0-9_$]+$", v):
                sys.exit(f"database/schema names must be plain identifiers, got {v!r}")
        self.jinja = jinja2.Environment(loader=jinja2.FileSystemLoader(SQL_DIR), undefined=jinja2.StrictUndefined,
                                        keep_trailing_newline=True)

    def set_agent(self, fqn):
        d, s, n = agent_parts(fqn)
        # the name is rendered into SQL templates and f-strings, so only plain identifiers are accepted
        if not all(re.match(r"^[A-Za-z0-9_$]+$", p or "") for p in (d, s, n)):
            sys.exit(f"agent must be DATABASE.SCHEMA.AGENT_NAME with plain identifiers, got {fqn!r}")
        self.agent_db, self.agent_schema, self.agent_name = d, s, n
        self.agent_fqn = f"{d}.{s}.{n}"

    @property
    def vars(self):
        return dict(db=self.db, fw=self.fw, scope_schema=self.scope_schema, wh=self.wh, role=self.role or "", agent_fqn=self.agent_fqn, agent_id=self.agent_fqn,
                    agent_db=self.agent_db, agent_schema=self.agent_schema, agent_name=self.agent_name)

    def render(self, name, **extra):
        return self.jinja.get_template(name).render(**{**self.vars, **extra})

    def connect(self):
        if self._conn is None or self._conn.is_closed():
            kw = dict(connection_name=self.connection) if self.connection else {}
            if self.role:
                kw["role"] = self.role
            # the database may not exist yet (first deploy); templates USE DATABASE themselves
            self._conn = connect(**kw, warehouse=self.wh, database=self.db, client_session_keep_alive=True)
        return self._conn

    def _reset(self):
        try:
            self._conn and self._conn.close()
        except Exception:  # noqa: BLE001
            pass
        self._conn = None

    def _run(self, statements, check=True, retries=4, script=False):
        """Runs statements in order; returns the last statement's rows (q) or a list of per-statement rows (script)."""
        last, done, results = None, 0, []
        for i in range(retries):
            try:
                cur = self.connect().cursor(DictCursor)
                for st in statements[done:]:
                    cur.execute(st)
                    results.append(cur.fetchall())
                    done += 1
                return results if script else (results[-1] if results else [])
            except Exception as e:  # noqa: BLE001
                last = f"{e}\n-- statement {done + 1}/{len(statements)}:\n{statements[done][:400] if done < len(statements) else ''}"
                # retry only failures that happen before any statement ran: a multi-statement script that lost its
                # session midway may already have run side-effecting CALLs (judge seeding, AI drafting), so it is not
                # re-run blindly
                if any(m in str(e) for m in RETRYABLE) and (done == 0 or not script):
                    self._reset()
                    time.sleep(2 + 2 * i)
                    continue
                break
        if check:
            sys.exit(f"\nSQL failed:\n{last}")
        return {"error": last}

    def q(self, sql, check=True):
        """Single statement -> list of row dicts (or {'error': ...} when check=False)."""
        return self._run([sql], check=check)

    def scalar(self, sql, check=True):
        rows = self.q(sql, check=check)
        if isinstance(rows, dict):
            return rows
        return next(iter(rows[0].values())) if rows else None

    def run_template(self, name, check=True, **extra):
        """Renders sql/<name> and runs it as one multi-statement script -> list of per-statement row lists."""
        return self.run_script(self.render(name, **extra), check=check)

    def run_script(self, sql, check=True):
        return self._run(split(sql), check=check, script=True)


def sf_from_args(args):
    env = load_env(getattr(args, "env", None))
    if getattr(args, "connection", None):
        env["connection"] = args.connection
    if getattr(args, "db", None):
        env["flywheel_db"] = args.db
    if getattr(args, "schema", None):
        env["flywheel_schema"] = args.schema
    if getattr(args, "scope_schema", None):
        env["scope_schema"] = args.scope_schema
    if getattr(args, "agent", None) == "":
        env["agent"] = None
    return SF(env, agent=getattr(args, "agent", None) or None)


def common_args(parser):
    parser.add_argument("--env", default=None, help="Path to env.yaml (default config/env.yaml)")
    parser.add_argument("--connection", "-c", default=None, help="Override the connection name (connections.toml)")
    parser.add_argument("--agent", default=None, help="Fully qualified agent (overrides env.yaml)")
    parser.add_argument("--db", default=None, help="Install database (overrides env.yaml flywheel_db; default: the agent's database)")
    parser.add_argument("--schema", default=None, help="Flywheel schema (overrides env.yaml flywheel_schema; default FLYWHEEL)")
    return parser


if __name__ == "__main__":
    # python3 scripts/sf.py render <template> -> print rendered SQL
    import argparse

    p = common_args(argparse.ArgumentParser())
    p.add_argument("cmd", choices=["render", "run"])
    p.add_argument("template")
    a = p.parse_args()
    s = sf_from_args(a)
    if a.cmd == "render":
        print(s.render(a.template))
    else:
        print(json.dumps(s.run_template(a.template), indent=1, default=str)[:4000])
