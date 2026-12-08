#!/usr/bin/env python3
"""Run the flywheel's derived steps on demand (resolve -> judge -> mine -> escalate -> facts -> experiment cost).

    python3 scripts/run_loop.py                                  # every default step, agent from config/env.yaml
    python3 scripts/run_loop.py --agent DB.SCHEMA.AGENT          # another registered agent
    python3 scripts/run_loop.py --steps judge,facts              # subset (resolve, judge, mine, link_runs, escalate,
                                                                 #         facts, experiment_compute)
    python3 scripts/run_loop.py --task                           # EXECUTE the agent's (suspended) task DAG once
    python3 scripts/run_loop.py --calibrate                      # also run CALIBRATE after the loop
    python3 scripts/run_loop.py --experiment 2                   # also brief 2 failing concepts and eval their variants

Simulation is not part of the loop: it is the app's Simulate button.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from sf import common_args, sf_from_args  # noqa: E402


def call(sf, sql):
    r = sf.q(sql, check=False)
    if isinstance(r, dict) and "error" in r:
        return {"error": r["error"][:600]}
    v = next(iter(r[0].values())) if r else None
    try:
        return json.loads(v) if isinstance(v, str) else v
    except json.JSONDecodeError:
        return v


def main():
    p = common_args(argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter))
    p.add_argument("--steps", default=None, help="Comma-separated loop steps (default: SETTINGS loop_steps)")
    p.add_argument("--task", action="store_true", help="EXECUTE TASK on the agent's loop DAG root instead of calling RUN_LOOP")
    p.add_argument("--calibrate", action="store_true", help="Run CALIBRATE after the loop")
    p.add_argument("--experiment", type=int, default=0, help="Brief N failing concepts and start evals for their variants")
    a = p.parse_args()
    sf = sf_from_args(a)
    aid = sf.agent_fqn.replace("'", "''")
    print(f"flywheel {sf.db}.{sf.fw}  agent {sf.agent_fqn}")

    if a.task:
        root = f"{sf.db}.{sf.fw}.{sf.agent_name}_LOOP_ROOT"
        r = sf.q(f"EXECUTE TASK {root}", check=False)
        print(f"EXECUTE TASK {root}: {r}")
        print(f"follow progress in {sf.fw}.LOOP_RUNS (each step logs a row)")
        return

    steps = "NULL"
    if a.steps:
        steps = "ARRAY_CONSTRUCT(" + ",".join("'" + s.strip().replace("'", "") + "'" for s in a.steps.split(",")) + ")"
    res = call(sf, f"CALL {sf.db}.{sf.fw}.RUN_LOOP('{aid}', {steps})")
    if isinstance(res, dict) and res.get("steps"):
        for s in res["steps"]:
            line = f"  {s['step']:<20} {s.get('status', '?'):<7} {s.get('sec', '')}s"
            print(line + (f"  {s['error']}" if s.get("error") else ""))
    else:
        print(res)

    if a.calibrate:
        print("calibration:")
        for jv, r in (call(sf, f"CALL {sf.db}.{sf.fw}.CALIBRATE('{aid}')") or {}).items():
            print(f"  {jv:<28} {r.get('status', ''):<10} {r.get('verdict', r)}")

    if a.experiment:
        print("briefs:", json.dumps(call(sf, f"CALL {sf.db}.{sf.fw}.DRAFT_BRIEFS('{aid}', {int(a.experiment)})"), indent=1))
        print("variants:", json.dumps(call(sf, f"CALL {sf.db}.{sf.fw}.RUN_VARIANTS('{aid}', {int(a.experiment)})"), indent=1))
        print("evals run asynchronously; the next loop's experiment_compute step updates RUN_COST / FRONTIER")


if __name__ == "__main__":
    main()
