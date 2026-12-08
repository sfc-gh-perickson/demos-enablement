"""Two demo agents. Every model they touch -- including the routing decision -- goes through the gateway."""

from __future__ import annotations

import ast
import operator
import os
from datetime import datetime
from zoneinfo import ZoneInfo

from strands import Agent, tool
from strands.decisions.llm_decision_model import LLMDecisionModel
from strands.models.routing import ClassifierStrategy, ModelRouter, RoutingCandidate

from .gateway_model import GatewayModel
from .snowflake_decision import SnowflakeDecisionModel

_OPS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.Pow: operator.pow, ast.USub: operator.neg, ast.UAdd: operator.pos,
}


def _eval(node: ast.AST) -> float:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_eval(node.left), _eval(node.right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_eval(node.operand))
    raise ValueError("only numbers and + - * / ** are allowed")


@tool
def calculator(expression: str) -> str:
    """Evaluate an arithmetic expression such as (129.99 + 899) * 0.5.

    Args:
        expression: Numbers combined with + - * / ** and parentheses.
    """
    return str(_eval(ast.parse(expression.replace(",", ""), mode="eval").body))


@tool
def current_time(timezone: str = "UTC") -> str:
    """Return the current time in ISO 8601.

    Args:
        timezone: IANA timezone name, e.g. UTC or America/New_York.
    """
    return datetime.now(ZoneInfo(timezone)).isoformat(timespec="seconds")


_ORDERS = {
    "A-1001": {"status": "delivered", "total": 129.99, "days_since_delivery": 12},
    "A-1002": {"status": "in_transit", "total": 54.50, "days_since_delivery": None},
    "A-1003": {"status": "delivered", "total": 899.00, "days_since_delivery": 41},
}


@tool
def lookup_order(order_id: str) -> dict:
    """Look up an order's status, total, and days since delivery.

    Args:
        order_id: Order identifier such as A-1001.
    """
    return _ORDERS.get(order_id.upper(), {"error": f"order {order_id} not found"})


@tool
def refund_policy() -> str:
    """Return the store's refund policy."""
    return "Full refund within 30 days of delivery. Store credit from 31-60 days. No refunds after 60 days."


def routed_model() -> ModelRouter:
    """A Strands ModelRouter whose routing decision is made by Snowflake Decision (or an LLM), via the gateway."""
    if os.environ.get("DECISION_BACKEND", "snowflake") == "snowflake":
        decision = SnowflakeDecisionModel()
    else:
        decision = LLMDecisionModel(GatewayModel(os.environ["DECISION_MODEL"], max_tokens=256))
    return ModelRouter(
        [
            RoutingCandidate(
                GatewayModel(os.environ["FAST_MODEL"], max_tokens=1024),
                name="fast",
                description=(
                    "Low cost, low latency. Only for a single lookup or one simple factual answer. "
                    "Not for questions that combine several orders, apply a policy, or compute a total."
                ),
            ),
            RoutingCandidate(
                GatewayModel(os.environ["SMART_MODEL"], max_tokens=2048),
                name="smart",
                description=(
                    "Multi-step reasoning: combining several orders or facts, applying refund or store-credit "
                    "policy, and calculating totals."
                ),
            ),
            RoutingCandidate(
                GatewayModel(os.environ["ALT_MODEL"], max_tokens=2048),
                name="alt",
                description="Different provider. Creative writing and drafting customer-facing prose.",
            ),
        ],
        strategy=ClassifierStrategy(
            decision,
            routing_policy="Prefer the cheapest candidate that can fully handle the request.",
        ),
    )


def support_agent(trace_attributes: dict[str, str] | None = None) -> Agent:
    return Agent(
        name="support-agent",
        model=routed_model(),
        tools=[lookup_order, refund_policy, calculator],
        system_prompt="You are a concise e-commerce support agent. Use tools for facts; never guess order data.",
        trace_attributes=trace_attributes,
        callback_handler=None,
    )


def ops_agent(trace_attributes: dict[str, str] | None = None) -> Agent:
    """A second agent on a fixed model, to show per-agent attribution side by side."""
    return Agent(
        name="ops-agent",
        model=GatewayModel(os.environ["FAST_MODEL"], max_tokens=1024),
        tools=[current_time, calculator],
        system_prompt="You are an internal ops assistant. Be brief.",
        trace_attributes=trace_attributes,
        callback_handler=None,
    )
