-- Agent Flywheel: one-time setup per install, run by ACCOUNTADMIN (or a role that can create roles and grant account
-- privileges). Don't fill this in by hand: `python3 scripts/deploy.py --emit-setup setup.sql [--experiments]
-- [--move-from-role ROLE]` writes a copy with every placeholder filled from env.yaml and the agents (their semantic
-- view schemas and every tool warehouse). By hand: replace the <...> placeholders, then run top to bottom. Idempotent.
-- An install is ONE schema (flywheel_schema)
-- inside the database where the agents live; run this once per install (another database = another install, other roles).
--
-- Three roles per install, named after the database:
--   <INSTALL_DB>_FLYWHEEL_ADMIN   owns the app, the flywheel schema and the loop: reads agent traces (including the
--                                 question / answer text of production requests), runs evaluations and (with MODIFY)
--                                 creates agent versions for experiments. Deploy and `snow app deploy` run as this role.
--   <INSTALL_DB>_FLYWHEEL_READER  SELECT-only, for Cortex Code reviews and expected-answer drafting: the read-only check in
--                                 the app is a backstop; this role is the real guarantee that model-written SQL cannot change anything.
--   <INSTALL_DB>_FLYWHEEL_USER    opens the app (USAGE on the application service) and nothing else.
--
-- The app runs as ADMIN alone (owner's rights, no secondary roles), so ADMIN itself must hold every grant below: a grant
-- that reaches your user only through another role works locally but not in the app. Everyone with USER sees what ADMIN
-- sees, including unredacted production questions: keep its membership to the people who should.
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
SET agent_wh        = '<AGENT_TOOL_WAREHOUSE>'; -- warehouse in the agent's tool_resources (DESCRIBE AGENT); Analyst runs SQL on it
SET app_user        = '<USER_WHO_RUNS_THE_APP>';

-- derived names (IDENTIFIER() takes a variable, so each is set once here)
SET admin_role   = UPPER($install_db) || '_FLYWHEEL_ADMIN';
SET reader_role  = UPPER($install_db) || '_FLYWHEEL_READER';
SET user_role    = UPPER($install_db) || '_FLYWHEEL_USER';
SET fw_fqn       = $install_db || '.' || $flywheel_schema;
SET agent_sch_fq = $install_db || '.' || $agent_schema;

USE ROLE ACCOUNTADMIN;

CREATE ROLE IF NOT EXISTS IDENTIFIER($admin_role) COMMENT = 'Agent Flywheel: app, deploy and loop for one install';
CREATE ROLE IF NOT EXISTS IDENTIFIER($reader_role) COMMENT = 'Agent Flywheel: SELECT-only role for Cortex Code and SQL drafting';
CREATE ROLE IF NOT EXISTS IDENTIFIER($user_role) COMMENT = 'Agent Flywheel: opens the app';
GRANT ROLE IDENTIFIER($reader_role) TO ROLE IDENTIFIER($admin_role);
GRANT ROLE IDENTIFIER($user_role) TO ROLE IDENTIFIER($admin_role);
GRANT ROLE IDENTIFIER($admin_role) TO USER IDENTIFIER($app_user);
GRANT ROLE IDENTIFIER($admin_role) TO ROLE SYSADMIN;   -- keep the role hierarchy tidy

-- compute: procedures, tasks, dynamic tables, evaluation runs
CREATE WAREHOUSE IF NOT EXISTS IDENTIFIER($wh) WAREHOUSE_SIZE = XSMALL AUTO_SUSPEND = 60 AUTO_RESUME = TRUE INITIALLY_SUSPENDED = TRUE;
GRANT USAGE, OPERATE ON WAREHOUSE IDENTIFIER($wh) TO ROLE IDENTIFIER($admin_role);
GRANT USAGE ON WAREHOUSE IDENTIFIER($wh) TO ROLE IDENTIFIER($reader_role);
-- Simulate and evaluation runs call the agent as ADMIN, and its Analyst tool runs SQL on its own warehouse
GRANT USAGE ON WAREHOUSE IDENTIFIER($agent_wh) TO ROLE IDENTIFIER($admin_role);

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

-- The app (SAR): ADMIN owns the schema, so it can create the application service, its stage and artifact repository.
-- It also needs BIND SERVICE ENDPOINT, which most accounts give every role through PUBLIC; if
--   SHOW GRANTS TO ROLE PUBLIC ->> SELECT * FROM $1 WHERE "privilege" = 'BIND SERVICE ENDPOINT';
-- returns nothing, uncomment:
-- GRANT BIND SERVICE ENDPOINT ON ACCOUNT TO ROLE IDENTIFIER($admin_role);
-- Credits per request (the cost axis of the Experiments frontier) come from ACCOUNT_USAGE.CORTEX_AGENT_USAGE_HISTORY.
-- USAGE_VIEWER covers it (and the other usage / billing views) without IMPORTED PRIVILEGES on all of SNOWFLAKE,
-- which would also expose login and access history. Without it, runs still complete and are compared on correct
-- rate only.
GRANT DATABASE ROLE SNOWFLAKE.USAGE_VIEWER TO ROLE IDENTIFIER($admin_role);

-- After `snow app deploy` (run as ADMIN): who may open the app. Grant USER to the people (or their roles) who should.
-- SET app_fqn = $fw_fqn || '.' || UPPER($install_db) || '_FLYWHEEL';
-- GRANT USAGE ON APPLICATION SERVICE IDENTIFIER($app_fqn) TO ROLE IDENTIFIER($user_role);
-- GRANT ROLE IDENTIFIER($user_role) TO USER <USER>;

---------------------------------------------------------------------------------------------------------- existing install
-- Only for an install first deployed as another role (e.g. SYSADMIN): move everything in the schema to ADMIN. Data, judges,
-- labels, tasks and eval datasets are kept. An application service's owner can't change: drop it (and its artifact
-- repository) here and redeploy as ADMIN; the app gets a new URL.
-- SET old_app = $fw_fqn || '.' || UPPER($install_db) || '_FLYWHEEL';
-- SET old_repo = $old_app || '_REPO';
-- DROP APPLICATION SERVICE IF EXISTS IDENTIFIER($old_app);
-- DROP ARTIFACT REPOSITORY IF EXISTS IDENTIFIER($old_repo);
-- GRANT OWNERSHIP ON ALL TABLES IN SCHEMA IDENTIFIER($fw_fqn) TO ROLE IDENTIFIER($admin_role) COPY CURRENT GRANTS;
-- GRANT OWNERSHIP ON ALL DYNAMIC TABLES IN SCHEMA IDENTIFIER($fw_fqn) TO ROLE IDENTIFIER($admin_role) COPY CURRENT GRANTS;
-- GRANT OWNERSHIP ON ALL VIEWS IN SCHEMA IDENTIFIER($fw_fqn) TO ROLE IDENTIFIER($admin_role) COPY CURRENT GRANTS;
-- GRANT OWNERSHIP ON ALL SEMANTIC VIEWS IN SCHEMA IDENTIFIER($fw_fqn) TO ROLE IDENTIFIER($admin_role) COPY CURRENT GRANTS;
-- GRANT OWNERSHIP ON ALL PROCEDURES IN SCHEMA IDENTIFIER($fw_fqn) TO ROLE IDENTIFIER($admin_role) COPY CURRENT GRANTS;
-- GRANT OWNERSHIP ON ALL FUNCTIONS IN SCHEMA IDENTIFIER($fw_fqn) TO ROLE IDENTIFIER($admin_role) COPY CURRENT GRANTS;
-- GRANT OWNERSHIP ON ALL TASKS IN SCHEMA IDENTIFIER($fw_fqn) TO ROLE IDENTIFIER($admin_role) COPY CURRENT GRANTS;
-- GRANT OWNERSHIP ON ALL STAGES IN SCHEMA IDENTIFIER($fw_fqn) TO ROLE IDENTIFIER($admin_role) COPY CURRENT GRANTS;
-- GRANT OWNERSHIP ON ALL CORTEX SEARCH SERVICES IN SCHEMA IDENTIFIER($fw_fqn) TO ROLE IDENTIFIER($admin_role) COPY CURRENT GRANTS;
-- GRANT OWNERSHIP ON ALL AGENTS IN SCHEMA IDENTIFIER($fw_fqn) TO ROLE IDENTIFIER($admin_role) COPY CURRENT GRANTS;
-- GRANT OWNERSHIP ON ALL DATASETS IN SCHEMA IDENTIFIER($fw_fqn) TO ROLE IDENTIFIER($admin_role) COPY CURRENT GRANTS;
-- GRANT OWNERSHIP ON ALL EXPERIMENTS IN SCHEMA IDENTIFIER($fw_fqn) TO ROLE IDENTIFIER($admin_role) COPY CURRENT GRANTS;
