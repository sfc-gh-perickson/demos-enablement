"""Optional, cosmetic: reshape client spans so each turn reads as one clean tree in Snowsight.

Not needed for client telemetry to work (see telemetry.py). With it, a turn reads

    invoke_agent support-agent
    +- cycle 1 . claude-haiku-4-5 -> lookup_order
    |  +- decision . route -> fast            (routing input/output on the span)
    |  |  +- chat snowflake-decision          (gateway)
    |  +- chat claude-haiku-4-5               (gateway)
    |  +- execute_tool lookup_order
    +- cycle 2 . claude-haiku-4-5 -> answer
       +- chat claude-haiku-4-5               (gateway)

instead of stock Strands spans, where every model call is a Strands "chat" span over the gateway's
"chat" span, cycles are anonymous, and the Snowflake Decision call has no readable input/output.
"""

from __future__ import annotations

import json
import os
from typing import Any, Sequence

from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import ReadableSpan, Span, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult

# Read by gateway_model._inject_headers and snowflake_decision.SnowflakeDecisionModel (via the hooks below).
enabled = False

# Fields the gateway already records on its chat span; on client spans they'd count the call twice.
_MODEL_FIELDS = ("gen_ai.request.model", "gen_ai.provider.name", "gen_ai.usage.")

# What each event-loop cycle did, keyed by its span id, so the exporter can name it after its work.
_cycles: dict[int, dict] = {}
_cycle_number: dict[int, int] = {}


def install(provider: TracerProvider) -> None:
    global enabled
    enabled = True
    # Prompts/responses as span attributes rather than one span event per message.
    os.environ.setdefault("OTEL_SEMCONV_STABILITY_OPT_IN", "gen_ai_latest_experimental,gen_ai_span_attributes_only")
    provider.add_span_processor(_CycleTracker())
    provider.add_span_processor(BatchSpanProcessor(_GatewayShapedExporter(OTLPSpanExporter())))


def traceparent() -> str | None:
    """traceparent for a gateway request, or None to use the default.

    Strands' own "chat" span is dropped at export (the gateway's chat span is the model call), so
    parent the gateway span on the chat span's parent, the event-loop cycle.
    """
    span = trace.get_current_span()
    parent = getattr(span, "parent", None)
    if not enabled or getattr(span, "name", None) != "chat" or parent is None:
        return None
    return f"00-{parent.trace_id:032x}-{parent.span_id:016x}-01"


def record_decision(body: str, payload: Any) -> None:
    """Put the routing question and answer on the Strands decision span, in gen_ai message form.

    The gateway records /v1/systemone calls but only extracts input/output messages for chat APIs,
    so without this the decision has no readable input or output anywhere in the trace.
    """
    span = trace.get_current_span()
    if not enabled or not span.is_recording() or not isinstance(payload, dict):
        return
    try:
        req = json.loads(body)
        state = json.loads(req["state"]) if isinstance(req.get("state"), str) else req.get("state", {})
        names = {c["key"]: c.get("name", c["key"]) for c in state.get("candidates", [])}
        answer = payload["answers"]["candidate"]
        choice = answer.get("choice")
        probs = ", ".join(f"{names.get(k, k)}={p:.2f}" for k, p in answer.get("probabilities", {}).items())
        summary = f"{names.get(choice, choice)} ({choice}) | confidence {answer.get('confidence', 0):.2f} | {probs}"
    except (KeyError, TypeError, ValueError):
        return
    candidates = "\n".join(f"- {names[c['key']]}: {c.get('description', '')}" for c in state.get("candidates", []))
    prompt = f"{state.get('latest_request', '')}\n\nCandidates:\n{candidates}"
    span.set_attribute("gen_ai.input.messages", json.dumps([{"role": "user", "parts": [{"type": "text", "content": prompt}]}]))
    span.set_attribute("gen_ai.output.messages", json.dumps([{"role": "assistant", "parts": [{"type": "text", "content": summary}]}]))
    span.set_attribute("gen_ai.decision.choice", names.get(choice, choice))
    span.set_attribute("gen_ai.decision.confidence", float(answer.get("confidence", 0)))


class _CycleTracker(SpanProcessor):
    def on_start(self, span: Span, parent_context: Context | None = None) -> None:
        if span.name == "execute_event_loop_cycle":
            _cycle_number[span.context.trace_id] = n = _cycle_number.get(span.context.trace_id, 0) + 1
            _cycles[span.context.span_id] = {"n": n, "model": None, "tools": []}

    def on_end(self, span: ReadableSpan) -> None:
        # Children end before their cycle, so the cycle's summary is complete by the time it's exported.
        info = _cycles.get(span.parent.span_id) if span.parent else None
        attrs = span.attributes or {}
        if info is not None and span.name == "chat":
            info["model"] = attrs.get("gen_ai.request.model")
        elif info is not None and span.name.startswith("execute_tool"):
            info["tools"].append(attrs.get("gen_ai.tool.name", span.name.removeprefix("execute_tool ")))
        if span.parent is None:
            _cycle_number.pop(span.context.trace_id, None)


class _GatewayShapedExporter(SpanExporter):
    """Drop Strands' chat spans and model/token fields so the gateway's chat span is the model call."""

    def __init__(self, inner: SpanExporter) -> None:
        self._inner = inner

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        return self._inner.export([self._shape(s) for s in spans if s.name != "chat"])

    @staticmethod
    def _shape(s: ReadableSpan) -> ReadableSpan:
        attrs = {k: v for k, v in (s.attributes or {}).items() if not k.startswith(_MODEL_FIELDS)}
        name = s.name
        info = _cycles.pop(s.context.span_id, None) if s.name == "execute_event_loop_cycle" else None
        if info is not None:
            # Its input.messages is the running history plus tool results, not what this cycle was asked;
            # the gateway chat span underneath has the exact prompt, so drop it here.
            name = f"cycle {info['n']} · {info['model'] or 'model'} → {', '.join(info['tools']) or 'answer'}"
            attrs.pop("gen_ai.input.messages", None)
            attrs["event_loop.cycle_number"] = info["n"]
            attrs["event_loop.tools"] = info["tools"]
        elif s.name == "decision" and "gen_ai.decision.choice" in attrs:
            name = f"decision · route → {attrs['gen_ai.decision.choice']}"
        return ReadableSpan(
            name=name, context=s.context, parent=s.parent, resource=s.resource, attributes=attrs,
            events=s.events, links=s.links, kind=s.kind, status=s.status, start_time=s.start_time,
            end_time=s.end_time, instrumentation_scope=s.instrumentation_scope,
        )

    def shutdown(self) -> None:
        self._inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self._inner.force_flush(timeout_millis)
