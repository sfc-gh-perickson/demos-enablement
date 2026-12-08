"""Telemetry modes.

gateway: no OpenTelemetry SDK, no collector, no backend. The gateway's own spans are the trace.
client:  Strands' built-in OTel spans (agent loop, cycles, tool calls, routing decisions) are exported
         straight to the gateway's OTLP endpoint. They share trace_id with the gateway spans, so one
         query over AGENT_TRACE_TABLE shows both sides of every turn. No collector, no backend:
         the exporter is configured entirely by the standard OTEL_EXPORTER_OTLP_TRACES_* variables.

--polish (client only) adds demo/trace_polish.py, which reshapes spans for a cleaner Snowsight tree.
It's cosmetic; nothing above depends on it.
"""

from __future__ import annotations

import os

from strands.telemetry import StrandsTelemetry

_telemetry: StrandsTelemetry | None = None


def setup(mode: str, polish: bool = False) -> None:
    global _telemetry
    if mode == "gateway":
        return
    if mode != "client":
        raise ValueError(f"unknown telemetry mode {mode!r}")
    # Normally these live in .env; derived here so a .env with just GATEWAY_URL + SNOWFLAKE_PAT works.
    os.environ.setdefault("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", os.environ["GATEWAY_URL"].rstrip("/") + "/telemetry/v1/traces")
    os.environ.setdefault("OTEL_EXPORTER_OTLP_TRACES_HEADERS", f"Authorization=Bearer%20{os.environ['SNOWFLAKE_PAT']}")
    os.environ.setdefault("OTEL_SERVICE_NAME", "strands-ai-gateway-demo")
    os.environ.setdefault("ANTHROPIC_OPEN_TELEMETRY", "false")  # Strands already traces each model call

    _telemetry = StrandsTelemetry()
    if polish:
        from . import trace_polish

        trace_polish.install(_telemetry.tracer_provider)
    else:
        _telemetry.setup_otlp_exporter()


def flush() -> None:
    if _telemetry is not None:
        _telemetry.tracer_provider.force_flush()
