"""Run scripted multi-turn conversations through the gateway.

    uv run python -m demo.run --telemetry gateway   # Act 2: zero client telemetry
    uv run python -m demo.run --telemetry client    # Act 3: + Strands OTel spans into the gateway
"""

from __future__ import annotations

import argparse
import time
import uuid

from dotenv import load_dotenv

load_dotenv()

from . import telemetry  # noqa: E402
from .agents import ops_agent, support_agent  # noqa: E402
from .gateway_model import TurnContext, agent_turn  # noqa: E402

CONVERSATIONS = [
    ("support-agent", "Support Agent", "support", [
        "What's the status of order A-1002?",
        "Order A-1003 was delivered a while ago. Can I still get a refund, and how much?",
        "Draft a short, friendly apology email for the delay on A-1002.",
    ]),
    ("support-agent", "Support Agent", "support", [
        "If I return A-1001 and keep A-1003, what's my total refund under the policy?",
    ]),
    ("ops-agent", "Ops Agent", "platform", [
        "What time is it in UTC?",
        "What's 17.5% of 48,200?",
    ]),
]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--telemetry", choices=["gateway", "client"], default="gateway")
    parser.add_argument("--polish", action="store_true", help="client only: cleaner span tree (demo/trace_polish.py)")
    args = parser.parse_args()
    telemetry.setup(args.telemetry, polish=args.polish)

    run_id = uuid.uuid4().hex[:8]
    print(f"run_id={run_id} telemetry={args.telemetry}\n")
    factories = {"support-agent": support_agent, "ops-agent": ops_agent}

    for i, (agent_id, agent_name, team, turns) in enumerate(CONVERSATIONS):
        conversation_id = f"demo-{run_id}-{i}"
        attributes = {"team": team, "demo_run": run_id, "telemetry_mode": args.telemetry}
        # One Agent per conversation keeps message history per thread. trace_attributes tags its client
        # spans (--telemetry client) the same way the gateway's spans are tagged from the request headers.
        agent = factories[agent_id](trace_attributes={"gen_ai.conversation.id": conversation_id, **attributes})
        for prompt in turns:
            ctx = TurnContext(
                conversation_id=conversation_id,
                agent_id=agent_id,
                agent_name=agent_name,
                attributes=attributes,
            )
            started = time.perf_counter()
            with agent_turn(ctx):
                result = agent(prompt)
            print(f"[{conversation_id}] {agent_id} ({time.perf_counter() - started:.1f}s)\n  > {prompt}\n  < {str(result).strip()[:300]}\n")

    telemetry.flush()
    print(f"Done. Query traces with: demo_run = '{run_id}'  (see sql/10_observability.sql)")


if __name__ == "__main__":
    main()
