-- Agent Flywheel: one-time setup per install, run by ACCOUNTADMIN (or a role that can create roles and grant account
-- privileges). Replace the <...> placeholders, then run top to bottom. Idempotent. An install is ONE schema (flywheel_schema)
-- inside the database where the agents live; run this once per install (another database = another install, other roles).
--
-- Two roles per install, named after the database:
--   <INSTALL_DB>_FLYWHEEL_ADMIN   runs the app, the deploy and the loop: owns the flywheel schema, reads agent traces, runs
--                                 evaluations and (with MODIFY) creates agent versions for experiments.
--   <INSTALL_DB>_FLYWHEEL_READER  SELECT-only, for Cortex Code reviews and expected-answer drafting: the read-only check in
--                                 the app is a backstop; this role is the real guarantee that model-written SQL cannot change anything.
--
-- Privileges follow the Cortex Agent evaluation and observability docs:
--   https://docs.snowflake.com/en/user-guide/snowflake-cortex/cortex-agents-evaluations  (Access control requirements)
--   https://docs.snowflake.com/en/user-guide/snowflake-cortex/cortex-agents-monitor      (observability access)

SET install_db      = '<AGENT_DB>';          -- database where the agents live; the install is a schema in it
SET flywheel_schema = 'FLYWHEEL';            -- the install's schema (deploy.py --schema / flywheel_schema)
SET agent_schema    = '<AGENT_SCHEMA>';      -- schema holding the agents (deploy.py --scope-schema if the install is limited to it)
SET sv_schema       = '<SV_DB>.<SV_SCHEMA>'; -- schema of the agents' semantic view(s) and their tables
SET sv_db           = '<SV_DB>';             -- database of that schema (IDENTIFIER() takes a variable, not an expression)
SET wh              = 'FLYWHEEL_WH';
SET app_user        = '<USER_WHO_RUNS_THE_APP>';

-- derived names (IDENTIFIER() takes a variable, so each is set once here)
SET admin_role   = UPPER($install_db) || '_FLYWHEEL_ADMIN';
SET reader_role  = UPPER($install_db) || '_FLYWHEEL_READER';
SET fw_fqn       = $install_db || '.' || $flywheel_schema;
SET agent_sch_fq = $install_db || '.' || $agent_schema;

USE ROLE ACCOUNTADMIN;

CREATE ROLE IF NOT EXISTS IDENTIFIER($admin_role) COMMENT = 'Agent Flywheel: app, deploy and loop for one install';
CREATE ROLE IF NOT EXISTS IDENTIFIER($reader_role) COMMENT = 'Agent Flywheel: SELECT-only role for Cortex Code and SQL drafting';
GRANT ROLE IDENTIFIER($reader_role) TO ROLE IDENTIFIER($admin_role);
GRANT ROLE IDENTIFIER($admin_role) TO USER IDENTIFIER($app_user);
GRANT ROLE IDENTIFIER($admin_role) TO ROLE SYSADMIN;   -- keep the role hierarchy tidy

-- compute: procedures, tasks, dynamic tables, evaluation runs
CREATE WAREHOUSE IF NOT EXISTS IDENTIFIER($wh) WAREHOUSE_SIZE = XSMALL AUTO_SUSPEND = 60 AUTO_RESUME = TRUE INITIALLY_SUSPENDED = TRUE;
GRANT USAGE, OPERATE ON WAREHOUSE IDENTIFIER($wh) TO ROLE IDENTIFIER($admin_role);
GRANT USAGE ON WAREHOUSE IDENTIFIER($wh) TO ROLE IDENTIFIER($reader_role);

-- the install: one schema in the agents' database, owned by the admin role. No CREATE DATABASE: the deploy never creates
-- databases. The schema is created here (not only by the deploy) so the reader's grants below work before the first deploy.
GRANT USAGE, CREATE SCHEMA ON DATABASE IDENTIFIER($install_db) TO ROLE IDENTIFIER($admin_role);
CREATE SCHEMA IF NOT EXISTS IDENTIFIER($fw_fqn) COMMENT = 'agent-flywheel install';
GRANT OWNERSHIP ON SCHEMA IDENTIFIER($fw_fqn) TO ROLE IDENTIFIER($admin_role) COPY CURRENT GRANTS;

-- Account-level by Snowflake design (no narrower grant exists): tasks (scheduled loop and Cortex Agent evaluations), Cortex
-- AI functions, and the observability application role. GET_AI_OBSERVABILITY_EVENTS, which is all the flywheel reads, still
-- returns events only for agents this role has MONITOR on (granted per schema below), so traces stay scoped to the install.
GRANT EXECUTE TASK ON ACCOUNT TO ROLE IDENTIFIER($admin_role);
GRANT DATABASE ROLE SNOWFLAKE.CORTEX_USER TO ROLE IDENTIFIER($admin_role);
GRANT DATABASE ROLE SNOWFLAKE.CORTEX_USER TO ROLE IDENTIFIER($reader_role);
-- If the account restricts models (CORTEX_MODELS_ALLOWLIST), allow the judge / draft models in SETTINGS
-- (default claude-sonnet-4-6, snowflake-arctic-embed-l-v2.0). Models outside the region need cross-region inference:
-- ALTER ACCOUNT SET CORTEX_ENABLED_CROSS_REGION = 'ANY_REGION';
GRANT APPLICATION ROLE SNOWFLAKE.AI_OBSERVABILITY_READER TO ROLE IDENTIFIER($admin_role);
-- question / answer text in traces (account-level too; still limited to MONITORed agents as above)
GRANT READ UNREDACTED AI OBSERVABILITY EVENTS TABLE ON ACCOUNT TO ROLE IDENTIFIER($admin_role);

-- the agents: read them, call them (Simulate), monitor and evaluate them. Repeat this block for each agent schema in the
-- install database (an install limited by --scope-schema only needs its own).
GRANT USAGE ON SCHEMA IDENTIFIER($agent_sch_fq) TO ROLE IDENTIFIER($admin_role);
GRANT USAGE, MONITOR ON ALL AGENTS IN SCHEMA IDENTIFIER($agent_sch_fq) TO ROLE IDENTIFIER($admin_role);
GRANT USAGE, MONITOR ON FUTURE AGENTS IN SCHEMA IDENTIFIER($agent_sch_fq) TO ROLE IDENTIFIER($admin_role);
-- MODIFY is only needed for Experiments (new agent versions) and promote / rollback; left out for a read-only trial:
-- GRANT MODIFY ON ALL AGENTS IN SCHEMA IDENTIFIER($agent_sch_fq) TO ROLE IDENTIFIER($admin_role);
-- GRANT MODIFY ON FUTURE AGENTS IN SCHEMA IDENTIFIER($agent_sch_fq) TO ROLE IDENTIFIER($admin_role);

-- the agents' tools: semantic views and their tables (Analyst runs as the caller). Same read access for the reader role,
-- which drafts expected answers by running the SQL Analyst generates (that SQL reads the base tables). The admin role
-- inherits all of this through the reader role.
GRANT USAGE ON DATABASE IDENTIFIER($sv_db) TO ROLE IDENTIFIER($reader_role);
GRANT USAGE ON SCHEMA IDENTIFIER($sv_schema) TO ROLE IDENTIFIER($reader_role);
GRANT SELECT ON ALL SEMANTIC VIEWS IN SCHEMA IDENTIFIER($sv_schema) TO ROLE IDENTIFIER($reader_role);
GRANT SELECT ON FUTURE SEMANTIC VIEWS IN SCHEMA IDENTIFIER($sv_schema) TO ROLE IDENTIFIER($reader_role);
GRANT SELECT ON ALL TABLES IN SCHEMA IDENTIFIER($sv_schema) TO ROLE IDENTIFIER($reader_role);
GRANT SELECT ON ALL VIEWS IN SCHEMA IDENTIFIER($sv_schema) TO ROLE IDENTIFIER($reader_role);
GRANT SELECT ON FUTURE TABLES IN SCHEMA IDENTIFIER($sv_schema) TO ROLE IDENTIFIER($reader_role);
-- Experiments copy a semantic view next to the original to test edits (never changing the original):
GRANT CREATE SEMANTIC VIEW ON SCHEMA IDENTIFIER($sv_schema) TO ROLE IDENTIFIER($admin_role);

-- the reader role sees the flywheel's own tables and views (future grants: works before the first deploy)
GRANT USAGE ON DATABASE IDENTIFIER($install_db) TO ROLE IDENTIFIER($reader_role);
GRANT USAGE ON SCHEMA IDENTIFIER($fw_fqn) TO ROLE IDENTIFIER($reader_role);
GRANT SELECT ON ALL TABLES IN SCHEMA IDENTIFIER($fw_fqn) TO ROLE IDENTIFIER($reader_role);
GRANT SELECT ON ALL VIEWS IN SCHEMA IDENTIFIER($fw_fqn) TO ROLE IDENTIFIER($reader_role);
GRANT SELECT ON FUTURE TABLES IN SCHEMA IDENTIFIER($fw_fqn) TO ROLE IDENTIFIER($reader_role);
GRANT SELECT ON FUTURE VIEWS IN SCHEMA IDENTIFIER($fw_fqn) TO ROLE IDENTIFIER($reader_role);
GRANT SELECT ON FUTURE DYNAMIC TABLES IN SCHEMA IDENTIFIER($fw_fqn) TO ROLE IDENTIFIER($reader_role);
