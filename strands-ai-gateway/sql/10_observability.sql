-- Observability for the Strands demo, straight from the gateway trace table.
-- No collector, no Jaeger/Langfuse, no OTel code in Act 2 -- this is all recorded by the gateway.
-- Needs MONITOR on the gateway to see other users' traces (your own are always visible).

-- The temp table needs a current database/schema.
USE SCHEMA CORTEX_GATEWAY_LAB.PUBLIC;

SET demo_run = '0ca0e1c1';

-- Gateway spans tagged by this run (baggage key demo_run -> http.request.header.baggage.demo_run)
CREATE OR REPLACE TEMP TABLE demo_spans AS
WITH tagged AS (
  SELECT DISTINCT trace:"trace_id"::string AS trace_id
  FROM TABLE(AGENT_TRACE_TABLE('SNOWFLAKE'))
  WHERE timestamp >= DATEADD('day', -1, CURRENT_TIMESTAMP())
    AND record_attributes:"http.request.header.baggage.demo_run"::string = $demo_run
)
SELECT t.trace:"trace_id"::string                                         AS trace_id,
       t.trace:"span_id"::string                                          AS span_id,
       t.record:"parent_span_id"::string                                  AS parent_span_id,
       t.record:"name"::string                                            AS span_name,
       t.scope:"name"::string                                             AS emitted_by,      -- aigateway/tracing vs strands
       t.record_attributes:"gen_ai.operation.name"::string                AS operation,
       t.record_attributes:"gen_ai.request.model"::string                 AS model,
       t.record_attributes:"gen_ai.conversation.id"::string               AS conversation_id,
       t.record_attributes:"gen_ai.agent.id"::string                      AS agent_id,
       -- gateway spans get these from baggage; client spans get them from demo/telemetry.py TurnAttributes
       COALESCE(t.record_attributes:"http.request.header.baggage.team"::string,
                t.record_attributes:"team"::string)                       AS team,
       COALESCE(t.record_attributes:"http.request.header.baggage.telemetry_mode"::string,
                t.record_attributes:"telemetry_mode"::string)             AS telemetry_mode,
       -- tokens from gateway spans only: Strands chat/decision spans report the same usage again
       IFF(t.scope:"name"::string = 'aigateway/tracing',
           TRY_TO_NUMBER(t.record_attributes:"gen_ai.usage.input_tokens"::string), NULL)  AS input_tokens,
       IFF(t.scope:"name"::string = 'aigateway/tracing',
           TRY_TO_NUMBER(t.record_attributes:"gen_ai.usage.output_tokens"::string), NULL) AS output_tokens,
       TRY_TO_NUMBER(t.record_attributes:"http.status_code"::string)      AS http_status,
       t.start_timestamp,
       t.timestamp,
       DATEDIFF('millisecond', t.start_timestamp, t.timestamp)            AS duration_ms,
       t.record_attributes                                                AS attrs
FROM TABLE(AGENT_TRACE_TABLE('SNOWFLAKE')) t
JOIN tagged g ON g.trace_id = t.trace:"trace_id"::string
WHERE t.timestamp >= DATEADD('day', -1, CURRENT_TIMESTAMP());

-- 1. One row per agent turn: how many model calls, which models, tokens, latency.
SELECT conversation_id, trace_id,
       MAX(agent_id)                                   AS agent_id,
       MIN(start_timestamp)                            AS started_at,
       DATEDIFF('millisecond', MIN(start_timestamp), MAX(timestamp)) AS turn_ms,
       COUNT_IF(emitted_by = 'aigateway/tracing')      AS model_calls,
       ARRAY_TO_STRING(ARRAY_AGG(DISTINCT model), ', ') AS models,
       SUM(input_tokens)                               AS input_tokens,
       SUM(output_tokens)                              AS output_tokens,
       COUNT_IF(http_status >= 400)                    AS errors
FROM demo_spans
GROUP BY conversation_id, trace_id
ORDER BY started_at;

-- 2. The routing story: the Snowflake Decision call vs the model it picked, per turn.
--    With DECISION_BACKEND=llm the decision call is DECISION_MODEL instead; it's the first call of the turn.
SELECT trace_id, start_timestamp, model, input_tokens, output_tokens, duration_ms,
       IFF(model = 'snowflake-decision', 'routing decision', 'agent call') AS role
FROM demo_spans
WHERE emitted_by = 'aigateway/tracing'
ORDER BY trace_id, start_timestamp;

-- 3. Attribution: tokens and latency by agent, team and model.
SELECT agent_id, team, model,
       COUNT(*)            AS calls,
       SUM(input_tokens)   AS input_tokens,
       SUM(output_tokens)  AS output_tokens,
       MEDIAN(duration_ms) AS median_ms,
       MAX(duration_ms)    AS max_ms
FROM demo_spans
WHERE emitted_by = 'aigateway/tracing'
GROUP BY ALL
ORDER BY agent_id, calls DESC;

-- 4. Act 3 only (--telemetry client): Strands' own spans in the same traces as the gateway's.
--    Agent loop, event-loop cycles, tool executions and decision spans sit next to the model calls.
--    One Strands chat span sits over each gateway chat span; tool spans carry arguments, result and status.
SELECT conversation_id, trace_id, emitted_by, span_name, model,
       DATEDIFF('millisecond', MIN(start_timestamp) OVER (PARTITION BY trace_id), start_timestamp) AS offset_ms,
       duration_ms,
       attrs:"gen_ai.tool.call.arguments"::string AS tool_args,
       attrs:"gen_ai.tool.call.result"::string    AS tool_result,
       attrs:"gen_ai.tool.status"::string         AS tool_status,
       attrs:"gen_ai.decision.answers"::string    AS decision_answers
FROM demo_spans
WHERE trace_id IN (SELECT trace_id FROM demo_spans WHERE telemetry_mode = 'client')
ORDER BY trace_id, start_timestamp;

-- 5. Read one turn's prompt + response (needs capture_payload.request_response: true).
SELECT model, attrs:"gen_ai.input.messages", attrs:"gen_ai.output.messages"
FROM demo_spans WHERE trace_id = '<trace_id>' AND emitted_by = 'aigateway/tracing';