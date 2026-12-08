-- Cortex AI Gateway setup for the Strands demo.
-- Every account already has one gateway named SNOWFLAKE; nothing to create.

-- 1. Endpoint the Strands app points at (base_url column). Append /v1 for the OpenAI SDK.
SHOW AI GATEWAYS;

-- 2. Current specification. The demo needs:
--      logging.enabled                      -> gateway spans for every model call
--      logging.enable_client_telemetry      -> accept Strands' own OTLP spans (Act 3)
--      logging.capture_payload.request_response -> prompts/responses in traces (optional)
DESCRIBE AI GATEWAY SNOWFLAKE;

-- 3. Only if DESCRIBE shows something missing. FROM SPECIFICATION replaces the WHOLE spec,
--    so paste in what DESCRIBE returned and edit it rather than running this blindly.
-- ALTER AI GATEWAY SNOWFLAKE FROM SPECIFICATION $$
-- schema_version: 1
-- models:
--   - name: '*'
-- logging:
--   enabled: true
--   enable_client_telemetry: true
--   capture_payload:
--     request_response: true
-- $$;

-- 4. Access. USAGE is granted to PUBLIC by default; MONITOR lets a role read everyone's traces.
-- GRANT USAGE   ON AI GATEWAY SNOWFLAKE TO ROLE strands_app_role;
-- GRANT MONITOR ON AI GATEWAY SNOWFLAKE TO ROLE platform_observability;

-- 5. PAT for the demo user (store it via /secrets or .env, never in code):
-- ALTER USER <me> ADD PROGRAMMATIC ACCESS TOKEN strands_demo DAYS_TO_EXPIRY = 7;
