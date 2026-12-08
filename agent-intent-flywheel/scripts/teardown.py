#!/usr/bin/env python3
"""Remove a flywheel install (one schema in the agents' database).

    python3 scripts/teardown.py --db DB --yes                       # drop DB.FLYWHEEL (the install schema only)
    python3 scripts/teardown.py --db DB --schema MY_FW --yes        # another install in the same database
    python3 scripts/teardown.py --agent DB.S.A --yes                # remove one agent's rows only (keeps the install)
    python3 scripts/teardown.py --experiment-aliases --yes          # also list flywheel-created agent versions (never dropped)

Drops only the install schema, and only when it is marked as one (COMMENT 'agent-flywheel ...' or a META table). Never
drops the database, other schemas, the target agent, its data, or AI observability events.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from sf import common_args, sf_from_args  # noqa: E402

# per-agent rows live in tables; views and dynamic tables over them follow on their own
SKIP_AGENT_DELETE = ("TRACE_BASE",)   # loop-maintained (09_facts), rebuilt by the next REFRESH_BASE


def main():
    p = common_args(argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter))
    p.add_argument("--yes", action="store_true", help="Required to actually drop anything")
    p.add_argument("--experiment-aliases", action="store_true", help="Print flywheel-created agent versions for manual cleanup")
    a = p.parse_args()
    sf = sf_from_args(a)
    fq = f"{sf.db}.{sf.fw}"
    rows = sf.q(f"SHOW SCHEMAS LIKE '{sf.fw}' IN DATABASE {sf.db}", check=False)
    if isinstance(rows, dict) or not rows:
        print(f"{fq} does not exist; nothing to do")
        return
    comment = str(rows[0].get("comment") or "")
    has_meta = sf.q(f"SELECT 1 FROM {sf.db}.INFORMATION_SCHEMA.TABLES WHERE TABLE_SCHEMA = '{sf.fw}' AND TABLE_NAME = 'META'",
                    check=False)
    if not comment.startswith("agent-flywheel") and not (isinstance(has_meta, list) and has_meta):
        sys.exit(f"{fq} is not a flywheel install (no 'agent-flywheel' comment, no META table); refusing to touch it")

    if a.experiment_aliases:
        rows = sf.q(f"SELECT AGENT_ID, VERSION_NAME, ALIAS FROM {fq}.AGENT_VERSIONS WHERE ORIGIN = 'EXPERIMENT'", check=False)
        for r in rows if isinstance(rows, list) else []:
            print(f"  experiment version {r['AGENT_ID']} {r['VERSION_NAME']} alias {r['ALIAS']}")

    if not a.yes:
        sys.exit("pass --yes to confirm")
    if a.agent:
        aid = sf.agent_fqn
        skip = ",".join(f"'{t}'" for t in SKIP_AGENT_DELETE)
        tables = sf.q(f"SELECT c.TABLE_NAME FROM {sf.db}.INFORMATION_SCHEMA.COLUMNS c "
                      f"JOIN {sf.db}.INFORMATION_SCHEMA.TABLES t ON t.TABLE_SCHEMA = c.TABLE_SCHEMA AND t.TABLE_NAME = c.TABLE_NAME "
                      f"WHERE c.TABLE_SCHEMA = '{sf.fw}' AND c.COLUMN_NAME = 'AGENT_ID' AND t.TABLE_TYPE = 'BASE TABLE' "
                      f"AND c.TABLE_NAME NOT IN ({skip})")
        for t in tables:
            sf.q(f"DELETE FROM {fq}.{t['TABLE_NAME']} WHERE AGENT_ID = '{aid}'")
        sf.q(f"CALL {fq}.REBUILD_OBS()")   # drop the agent's branch from V_RAW_EVENTS
        print(f"removed {aid} rows from {len(tables)} tables in {fq}")
    else:
        sf.q(f"DROP SCHEMA IF EXISTS {fq}")
        print(f"dropped {fq} (database {sf.db} kept)")


if __name__ == "__main__":
    main()
