# Strands Agents + Snowflake Cortex AI Gateway

Strands agents whose model calls all go through Cortex AI Gateway: the agent's own calls *and* the routing decisions.
Observability comes from the gateway, with no OTel collector, Jaeger, Langfuse or CloudWatch to set up.

## The pitch

| | Strands on its own ([docs](https://strandsagents.com/docs/user-guide/sdk/observability-evaluation/observability/)) | Strands → Cortex AI Gateway |
|---|---|---|
| Model-call traces (model, tokens, latency, errors) | OTel SDK + exporter + collector + a backend you run | Recorded by the gateway for every request |
| Prompts / responses | Instrument and store them yourself | `capture_payload.request_response: true`, kept in your account under RBAC |
| Turn / conversation / agent grouping | Spans you emit | Three headers: `traceparent`, `x-snowflake-ai-gateway-conversation-id`, `baggage` |
| Agent-loop + tool spans | OTLP to your backend | Same OTLP exporter, aimed at `<gateway>/telemetry/v1/traces` |
| Cost attribution, quotas, access | Build it | Gateway cost management, `GRANT/REVOKE USAGE ON AI GATEWAY` |
| Multi-provider models | One provider per SDK class | One OpenAI-compatible endpoint for Claude, GPT, Llama, ... |

## What's in here

```
demo/gateway_model.py  GatewayModel: Claude -> gateway /v1/messages, others -> /v1/chat/completions; adds turn headers
demo/agents.py         support-agent (ModelRouter + ClassifierStrategy) and ops-agent (fixed model)
demo/snowflake_decision.py  Strands DecisionModel backed by snowflake-decision, via the gateway
demo/telemetry.py      --telemetry gateway (no OTel at all) | client (stock Strands OTel -> gateway OTLP, env-configured)
demo/trace_polish.py   optional (--polish): cosmetic span reshaping for a cleaner Snowsight tree
demo/run.py            scripted multi-turn conversations
sql/00_setup.sql       endpoint, spec, grants, PAT
sql/10_observability.sql  turns, routing decisions, attribution, client+gateway span timeline
```

**Decision models / routing.** Strands ships `strands.models.routing.ModelRouter` with a `ClassifierStrategy`, which
asks a `DecisionModel` a single closed question: "which candidate should take this request?"
`demo/snowflake_decision.py` implements that `DecisionModel` on
[Snowflake Decision](https://docs.snowflake.com/en/user-guide/snowflake-cortex/snowflake-decision) (`snowflake-decision`)
using the gateway's `POST <gateway>/v1/systemone` endpoint. That endpoint is in Public Preview and comes from the launch blog; it isn't in the
AI Gateway docs yet. It uses the same System One wire format Strands already implements for its hosted decision providers, so
the class reuses Strands' request building and response parsing (probabilities, confidence, `Uncertain` below
`min_confidence`) and only adds its own transport, which attaches the turn headers. Each support-agent turn therefore shows up as a
`snowflake-decision` span followed by the candidate it picked (`fast` haiku / `smart` sonnet / `alt` gpt-5.2).
To compare against an LLM making the routing decision, set `DECISION_BACKEND=llm`. The Strands routing API is marked provisional.

Sanity check via `AI_COMPLETE`, using the classifier's payload shape (including Strands' `null` choice criteria): the three
demo prompts route to fast (p=0.96), smart (p=0.70) and alt (p=0.94).

## Setup

```bash
uv sync
cp .env.example .env     # set GATEWAY_URL (SHOW AI GATEWAYS -> base_url) and SNOWFLAKE_PAT
```
Run `sql/00_setup.sql` to check the gateway spec. It needs `logging.enabled`, and Act 3 also needs `enable_client_telemetry`.

## Talk track

1. **Act 1, the usual setup.** Show the Strands observability page: OTel SDK, exporter, collector, backend, dashboards.
2. **Act 2, gateway only.** `uv run python -m demo.run --telemetry gateway`. There's no OpenTelemetry in the process.
   Open Snowsight → AI Gateway → Observability / Trace analytics, then run `sql/10_observability.sql` with the printed
   `run_id`: turns, conversations, routing decision vs chosen model, tokens and latency by agent/team/model.
3. **Act 3, client spans included.** `uv run python -m demo.run --telemetry client`. Strands' agent loop, cycle, tool and
   `decision` spans go to the gateway's OTLP endpoint and share `trace_id` with the gateway spans (query 4).
   Show how little that took. The whole client side is two env vars and one call:
   ```
   OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=<gateway>/telemetry/v1/traces
   OTEL_EXPORTER_OTLP_TRACES_HEADERS=Authorization=Bearer%20<PAT>
   StrandsTelemetry().setup_otlp_exporter()
   ```
   plus `Agent(trace_attributes={"gen_ai.conversation.id": ...})` so client spans thread with the gateway's. Compare
   with the AWS path: an ADOT collector (sidecar or Lambda layer) and its config, IAM roles for X-Ray/CloudWatch,
   a trace backend and dashboards to stand up, and model-call spans you still have to instrument yourself. Here the
   gateway already records every model call, and the spans land in an event table in your account under RBAC.
   Optional: add `--polish` for a cleaner tree in Snowsight (Strands' duplicate `chat` spans dropped, named cycles,
   routing input/output on the decision span). It's cosmetic; see `demo/trace_polish.py`.
4. **Act 4, governance.** Payload capture with `exclude_tags`, cost management by user, and
   `REVOKE USAGE ON AI GATEWAY SNOWFLAKE FROM ROLE ...` as the kill switch.

## Notes
- `SnowflakeDecisionModel` imports Strands' private `_system_one_http_adapter`, and `GatewayModel` overrides `OpenAIModel._get_client` (a private method). Re-check both after upgrading Strands.
- `strands-agents-tools` 0.9 removed `calculator`/`current_time`, so both are small local tools here.
- Baggage values are stored as sent. Don't put secrets or PII in `TurnContext.attributes`.
