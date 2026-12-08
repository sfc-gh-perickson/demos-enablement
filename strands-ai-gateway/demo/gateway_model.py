"""Strands model provider that sends every call through Snowflake Cortex AI Gateway.

The gateway records a span for each request on its own (model, tokens, latency, errors,
optionally the payload). The only thing the client contributes is three headers, which turn
isolated requests into agent turns and conversations in AGENT_TRACE_TABLE:

    traceparent                              -> trace_id  (one agent turn)
    x-snowflake-ai-gateway-conversation-id   -> conversation_id
    baggage: gen_ai.agent.*, team=...        -> agent identity + custom attributes
"""

from __future__ import annotations

import contextvars
import os
import secrets
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from typing import Any, AsyncGenerator, AsyncIterator, Iterator
from urllib.parse import quote

import anthropic
import httpx
import httpx2  # anthropic>=2 rejects plain httpx clients
import openai
from opentelemetry import propagate, trace
from strands.models.anthropic import AnthropicModel
from strands.models.openai import OpenAIModel

from . import trace_polish


@dataclass
class TurnContext:
    """Who is calling and which turn/conversation the next model calls belong to."""

    conversation_id: str
    agent_id: str
    agent_name: str
    agent_version: str = "1"
    attributes: dict[str, str] = field(default_factory=dict)  # e.g. team, tenant, use_case
    trace_id: str = field(default_factory=lambda: secrets.token_hex(16))


_turn: contextvars.ContextVar[TurnContext | None] = contextvars.ContextVar("turn", default=None)


@contextmanager
def agent_turn(ctx: TurnContext) -> Iterator[TurnContext]:
    """Group every model call made inside this block into one gateway trace."""
    token = _turn.set(ctx)
    try:
        yield ctx
    finally:
        _turn.reset(token)


def _baggage(ctx: TurnContext) -> str:
    items = {
        "gen_ai.agent.id": ctx.agent_id,
        "gen_ai.agent.name": ctx.agent_name,
        "gen_ai.agent.version": ctx.agent_version,
        **ctx.attributes,
    }
    return ",".join(f"{k}={quote(str(v), safe='')}" for k, v in items.items())


async def _inject_headers(request: httpx.Request) -> None:
    ctx = _turn.get()
    if ctx is None:
        return
    span_ctx = trace.get_current_span().get_span_context()
    if span_ctx.is_valid:
        # Strands OTel is on (Act 3): propagate its real trace so client + gateway spans join.
        carrier: dict[str, str] = {}
        propagate.inject(carrier)
        request.headers["traceparent"] = trace_polish.traceparent() or carrier["traceparent"]
    else:
        # No OTel SDK at all (Act 2): mint the turn's trace id ourselves.
        request.headers["traceparent"] = f"00-{ctx.trace_id}-{secrets.token_hex(8)}-01"
    request.headers["x-snowflake-ai-gateway-conversation-id"] = ctx.conversation_id
    request.headers["baggage"] = _baggage(ctx)


def GatewayModel(model_id: str, **params: object) -> OpenAIModel | AnthropicModel:
    """Pick the gateway endpoint the model speaks: Claude is only served on /v1/messages."""
    if model_id.startswith("claude-"):
        return GatewayAnthropicModel(model_id, **params)
    return GatewayOpenAIModel(model_id, **params)


class GatewayAnthropicModel(AnthropicModel):
    """AnthropicModel pointed at the gateway's Anthropic-compatible /v1/messages endpoint, with turn headers."""

    def __init__(self, model_id: str, max_tokens: int = 1024, **params: object) -> None:
        self._base_url = os.environ["GATEWAY_URL"].rstrip("/")
        self._token = os.environ["SNOWFLAKE_PAT"]
        super().__init__(client=self._new_client(None), model_id=model_id, max_tokens=max_tokens, params=params or None)

    def _new_client(self, http: httpx2.AsyncClient | None) -> anthropic.AsyncAnthropic:
        return anthropic.AsyncAnthropic(api_key=None, auth_token=self._token, base_url=self._base_url, http_client=http)

    async def stream(self, *args: Any, **kwargs: Any) -> AsyncGenerator[Any, None]:
        # Fresh clients per call: Strands runs each sync agent call on its own event loop.
        async with httpx2.AsyncClient(timeout=120, event_hooks={"request": [_inject_headers]}) as http:
            async with self._new_client(http) as client:
                self.client = client
                async for event in super().stream(*args, **kwargs):
                    yield event


class GatewayOpenAIModel(OpenAIModel):
    """OpenAIModel pointed at the gateway's OpenAI-compatible endpoint, with turn headers."""

    def __init__(self, model_id: str, **params: object) -> None:
        if "max_tokens" in params:  # GPT-5 models reject max_tokens on chat completions
            params["max_completion_tokens"] = params.pop("max_tokens")
        super().__init__(model_id=model_id, params=params or None)
        self._base_url = os.environ["GATEWAY_URL"].rstrip("/") + "/v1"
        self._token = os.environ["SNOWFLAKE_PAT"]

    @asynccontextmanager
    async def _get_client(self) -> AsyncIterator[openai.AsyncOpenAI]:
        # Fresh clients per request, like the base class, so asyncio connections aren't shared.
        async with httpx.AsyncClient(timeout=120, event_hooks={"request": [_inject_headers]}) as http:
            async with openai.AsyncOpenAI(api_key=self._token, base_url=self._base_url, http_client=http) as client:
                yield client
