"""SETTINGS access shared by the API, evalconfig and sim.

V_SETTINGS resolves a registered agent's value: its own row overrides the '*' default. SETTINGS holds the
raw rows (read it only when the '*' default must not apply). `query` is any callable (sql, params) -> list of row dicts;
`db` is the flywheel schema as DB.SCHEMA (None = the connection's current schema, as sim runs it).
"""
import json

DEFAULT_MODEL = "claude-sonnet-4-6"   # judge / draft / Cortex Code model when settings and env do not name one


def parse(v):
    """VARIANT values arrive as JSON text, e.g. '"claude-sonnet-4-6"'."""
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return v
    return v


def _table(db, table):
    return f"{db}.{table}" if db else table


def get_settings(query, agent, keys, db=None, table="V_SETTINGS"):
    """{key: value} for the keys that have a row; missing keys are absent."""
    ph = ", ".join(["%s"] * len(keys))
    rows = query(f"SELECT KEY, VALUE FROM {_table(db, table)} WHERE AGENT_ID = %s AND KEY IN ({ph})", (agent, *keys))
    return {r["KEY"]: parse(r["VALUE"]) for r in rows}


def get_setting(query, agent, key, default=None, db=None, table="V_SETTINGS"):
    v = get_settings(query, agent, [key], db, table).get(key)
    return default if v is None else v


def set_setting(query, agent, key, value, note, db=None):
    """Upsert the agent's own row (the note is only written when the row is new)."""
    val = json.dumps(value)
    query(f"""MERGE INTO {_table(db, "SETTINGS")} t USING (SELECT %s AS A, %s AS K) s ON t.AGENT_ID = s.A AND t.KEY = s.K
              WHEN MATCHED THEN UPDATE SET VALUE = PARSE_JSON(%s)
              WHEN NOT MATCHED THEN INSERT (AGENT_ID, KEY, VALUE, NOTE) VALUES (s.A, s.K, PARSE_JSON(%s), %s)""",
          (agent, key, val, val, note))
