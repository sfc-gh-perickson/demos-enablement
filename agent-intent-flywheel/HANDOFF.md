# Agent Flywheel: getting started in your account

This sets up the Agent Flywheel next to your Cortex Agent and runs it on **your evaluation data only**: it reads the
traces of Cortex Agent evaluation runs on your eval set, never production traffic. Everything is created inside one
schema (`FLYWHEEL` by default) in the database where your agent lives, alongside the agent's own schemas.

What a fresh install gives you:

| Step | Result |
|---|---|
| Flywheel deploy | 18 SQL templates, no agent at deploy time |
| Add agent (app) | concepts, personas, rules, default judges (answer correctness, tool selection, tool execution), suspended loop task, eval set v1 = your eval table |
| First eval run | every question answered and traced (roughly 5 minutes per 50 questions) |
| Loop | every trace classified (concepts, persona) and judged; correct = score > 0.6 |
| App | every page loads; concept counts agree across pages; production excluded |

## 1. Prerequisites

- A connection to your account in `~/.snowflake/connections.toml` (the scripts use `snowflake-connector-python`; the
  Snowflake CLI `snow` is needed only for Snowflake App Runtime, step 6c).
- Python 3.11+ and Node 20+. Either:
  - conda: `conda env create -f environment.yml && conda activate agent-flywheel` (installs Python, Node and the
    packages), or
  - pip: `pip install -r requirements.txt`, with Node 20+ installed separately (it builds the web app once).
- Cortex Agent **observability** recording for the agent (on by default), and access to Cortex AI functions and models
  (`claude-sonnet-4-6` for judges and drafting, `snowflake-arctic-embed-l-v2.0` for embeddings).

## 2. Account setup (once, by ACCOUNTADMIN)

Generate the setup script for your install from `config/env.yaml` (step 3: `connection`, `flywheel_db`, optional
`scope_schema`, `warehouse`) and the agents themselves, then run it in Snowsight or any SQL client as ACCOUNTADMIN:

```bash
# any role that can see the agents (the admin role doesn't exist yet); --experiments adds MODIFY on the agents
FLYWHEEL_ROLE=SYSADMIN python3 scripts/deploy.py --emit-setup setup.sql [--experiments]
```

It fills in `scripts/setup_account.sql` (the one place the grants are written): the agents in scope, every semantic
view schema their tools use and every warehouse any of their versions runs on, found read-only. It creates
`<YOUR_DB>_FLYWHEEL_ADMIN` (owns and runs the app, deploy and loop), `<YOUR_DB>_FLYWHEEL_READER` (SELECT only, used for
model-written SQL) and `<YOUR_DB>_FLYWHEEL_USER` (opens the app), creates the flywheel schema `<YOUR_DB>.FLYWHEEL`,
and grants: `USAGE, CREATE SCHEMA` on `<YOUR_DB>`, the warehouses, `EXECUTE TASK`, `SNOWFLAKE.CORTEX_USER`, AI
observability read (unredacted), `USAGE`/`MONITOR` on all and future agents in the agent schema, and `SELECT` on the
semantic views and tables. `MODIFY` on the agents is added only with `--experiments`. An install first deployed as
another role: add `--move-from-role <ROLE>` (drops the app, moves every object in the schema to the admin role).

Optional: cost columns (credits per request) read `SNOWFLAKE.ACCOUNT_USAGE.CORTEX_AGENT_USAGE_HISTORY`, which needs
`GRANT IMPORTED PRIVILEGES ON DATABASE SNOWFLAKE TO ROLE <YOUR_DB>_FLYWHEEL_ADMIN`. The script doesn't grant it.

The database must already exist. The flywheel only creates its own schema; it never writes to your data schemas.

## 3. Configure

```bash
cp config/env.example.yaml config/env.yaml
```

```yaml
connection: <your connection name>
role: <YOUR_DB>_FLYWHEEL_ADMIN
warehouse: <warehouse>
flywheel_db: <YOUR_DB>      # the agent's database; the flywheel is one schema in it
flywheel_schema: FLYWHEEL   # default
scope_schema:               # optional: only agents in this schema of <YOUR_DB>
agent:                      # leave empty; you add the agent in the app
```

## 4. Your eval set as a table

The flywheel takes an existing eval table as eval set v1, as-is. Columns:

| Column | Content |
|---|---|
| `INPUT_QUERY` | the question exactly as asked (dates and other parameters filled in) |
| `GROUND_TRUTH` | `OBJECT_CONSTRUCT('ground_truth_output', <reference answer>, 'ground_truth_invocations', [{'tool_name': '<your_tool>'}])` |
| `QUESTION_ID` | optional: your own id |
| `CATEGORY`, `PERSONA`, `COMPLEXITY` | optional |

Example: questions kept in a spreadsheet, loaded unchanged into `<YOUR_DB>.<SCHEMA>.QUESTIONS_RAW`, with columns
`QUESTION_ID`, `QUESTION`, `REFERENCE_ANSWER`, `PERSONA` and `CATEGORY`:

```sql
CREATE OR REPLACE TABLE <YOUR_DB>.<SCHEMA>.EVAL_SET_V1 AS
SELECT TRIM(QUESTION) AS INPUT_QUERY,
       OBJECT_CONSTRUCT(
         'ground_truth_output', TRIM(REFERENCE_ANSWER),
         'ground_truth_invocations', ARRAY_CONSTRUCT(OBJECT_CONSTRUCT('tool_name', '<your_tool>'))) AS GROUND_TRUTH,
       QUESTION_ID, PERSONA, LOWER(COALESCE(NULLIF(TRIM(CATEGORY), ''), 'unlabeled')) AS CATEGORY
FROM <YOUR_DB>.<SCHEMA>.QUESTIONS_RAW
WHERE NULLIF(TRIM(REFERENCE_ANSWER), '') IS NOT NULL;
```

Questions without a reference answer are left out; once the app is running you can add expected answers for them on
**Configure Evaluation** (Draft expected answer) and they join the next eval set version.

## 5. Deploy the flywheel (no agent yet)

```bash
python3 scripts/deploy.py --no-agent --check   # renders every template, changes nothing
python3 scripts/deploy.py --no-agent           # creates the flywheel's tables, procedures and views in <YOUR_DB>.FLYWHEEL
```

Add `--scope-schema <AGENT_SCHEMA>` to limit the install to one schema's agents. `--emit install.sql` writes one
rendered script instead, to run from a Snowsight worksheet.

## 6. Start the app

Pick one. All three use the same install from step 5, and in all three Cortex Code (Draft expected answer,
Draft questions for untested concepts, Improve) runs **inside Snowflake** through the Coding Agent
(`SNOWFLAKE.CORTEX.AGENT_RUN`), so no Cortex Code CLI is needed anywhere. The role needs `SNOWFLAKE.CORTEX_USER`.

**a. Local Python**

```bash
cd app/web && npm install && npm run build && cd ../..
python3 app/server.py                          # http://localhost:9000  (PORT=... to change)
```

**b. Docker**

```bash
docker build -t agent-flywheel .
docker run --rm -p 9000:9000 -v ~/.snowflake:/home/flywheel/.snowflake:ro -e SNOWFLAKE_HOME=/home/flywheel/.snowflake \
  -e SNOWFLAKE_CONNECTION=<connection> -e FLYWHEEL_DB=<YOUR_DB> -e FLYWHEEL_WAREHOUSE=<warehouse> -e FLYWHEEL_ROLE=<YOUR_DB>_FLYWHEEL_ADMIN \
  agent-flywheel                                # http://localhost:9000
```

Or `SNOWFLAKE_CONNECTION=<connection> FLYWHEEL_DB=<YOUR_DB> docker compose up --build`. The connection must not use
browser SSO (`externalbrowser`), which cannot open a browser from a container: use a programmatic access token,
key-pair (the key file must be inside the mounted folder) or password connection.

**c. Snowflake App Runtime (runs in your account, no laptop needed)**

Needs Snowflake CLI 3.30+ and serverless Python on the account
(`snow app setup --capabilities --format json` shows `"serverless": true` and `"python-serverless": true`).
Write your install into `app.yml` (app name `<YOUR_DB>_FLYWHEEL`, database, schema, warehouse), then:

```bash
python3 scripts/deploy.py --emit-app-yml
snow app validate
snow app deploy -c <connection> --role <YOUR_DB>_FLYWHEEL_ADMIN   # builds the UI and the API, prints the app URL
# the app runs as this role alone (no secondary roles) and its owner can't change later: deploy as the admin role
```

The app runs as its own service identity (owner's rights) using its session token: grant the deploying role's
access (as in `setup_account.sql`) and share the app with the roles that should use it. Background jobs live in the
app's memory, so a restart cancels a running job; everything else is stored in Snowflake.

The sidebar shows the install (`<YOUR_DB>.FLYWHEEL`). With no agent registered it opens on **Add your first agent**.

## 7. Add the agent, eval data only

In the **Add agent** panel:

1. Agent: pick `<YOUR_DB>.<AGENT_SCHEMA>.<AGENT_NAME>` (the panel lists agents in the install's scope not yet added)
   and **Check setup**. Every line should be green; each red line says how to fix it. Agents outside the scope are
   rejected.
2. **Traces to analyse: Eval-set runs only.** Production traces are then excluded from every step and page.
3. **Existing eval table:** `<YOUR_DB>.<SCHEMA>.EVAL_SET_V1`. It becomes eval set v1 unchanged; nothing is generated.
4. **Add agent.** Onboarding runs step by step (about 3 minutes): reads the agent and drafts personas, rules and
   concepts → settings → default judges → scheduled loop (created suspended) → links existing evaluation runs →
   eval set v1 → processes traces.

## 8. First evaluation run

On **Evaluation Results**, run eval set v1 on the agent (or `CALL <YOUR_DB>.FLYWHEEL.START_EVAL('<agent fqn>',
'DEFAULT', 1, NULL, NULL)`). A full run takes roughly 5 minutes per 50 questions. Traces appear a few minutes after
the run starts. Then click **Run the loop now** on the Overview page (resolve → judge → mine → facts), and the pages fill
in:

- **Overview / Production**: the eval-set runs, by concept and persona, judged correct or not.
- **Agent ontology**: concepts the questions are about, which data answered them, and proposed new concepts.
- **Judges**: the reference-free judges, with calibration against your labels.
- **Configure Evaluation**: questions answered badly on concepts the eval set barely tests → draft expected answer
  → approve → create the next eval set version.
- **Experiments / Improve**: try agent changes and compare them on the same eval set.

The sidebar switch **Traces analysed** is set to **Eval set only**. Leave it there to keep production out.

## 9. Scheduling (optional)

The loop task `FLYWHEEL.<AGENT_NAME>_LOOP_ROOT` is created suspended. To run the loop on a schedule:

```sql
ALTER TASK <YOUR_DB>.FLYWHEEL.<AGENT_NAME>_LOOP_ROOT RESUME;
```

## What gets created, and where

Everything the flywheel creates is listed here. It writes to three places only: account-level roles and grants
(step 2, done once by ACCOUNTADMIN), its own schema `<YOUR_DB>.FLYWHEEL`, and, **only when you run an experiment**,
new versions on your agent and copies of a semantic view. It never changes your data tables, your semantic views,
your agent's existing versions or its default version.

### Account level (scripts/setup_account.sql, run once by ACCOUNTADMIN)

| Object | What | Why |
|---|---|---|
| Role `<YOUR_DB>_FLYWHEEL_ADMIN` | runs the app, the deploy and the loop | owns the flywheel schema |
| Role `<YOUR_DB>_FLYWHEEL_READER` | SELECT only, granted to the admin role | the role model-written SQL (Cortex Code drafting) runs as, so it cannot change anything |
| Role `<YOUR_DB>_FLYWHEEL_USER` | `USAGE` on the application service | opens the app; it sees what the admin role sees, including unredacted production questions |
| Grants to the admin role | `USAGE, OPERATE` on the warehouse; `USAGE, CREATE SCHEMA` on `<YOUR_DB>`; `EXECUTE TASK` and `READ UNREDACTED AI OBSERVABILITY EVENTS TABLE` (account level); `SNOWFLAKE.CORTEX_USER`; `SNOWFLAKE.AI_OBSERVABILITY_READER`; `USAGE, MONITOR` on all and future agents in the agent schema (`MODIFY` optional); `CREATE SEMANTIC VIEW` on the semantic views' schema | read each agent's traces and run evaluations; `MODIFY` and `CREATE SEMANTIC VIEW` are used only by experiments |
| Grants to the reader role | `USAGE` on the warehouse; `SNOWFLAKE.CORTEX_USER`; `SELECT` on the agent's semantic views and their tables, and on the flywheel schema | read-only drafting of expected answers |

Besides the schema, only the warehouse (if missing) is created: no database, user, integration or network rule.

### Inside `<YOUR_DB>.FLYWHEEL` (scripts/deploy.py, then onboarding)

The deploy creates one schema, tagged `COMMENT 'agent-flywheel install'`. Your own schemas in the same database are
never written to, and teardown drops only this one. Its objects, by area:

| Area | Contents | Holds |
|---|---|---|
| Control | 5 tables, 5 procedures, 4 tasks per agent, `META` | registered agents, onboarding and loop run logs; `ONBOARD_AGENT`, `SETUP_CHECK`, `RUN_LOOP`; the loop task graph `<AGENT_NAME>_LOOP_ROOT` → `_JUDGE` → `_MINE` → `_ESCALATE`, created **suspended**; `META` holds the deploy record and the install `scope` (`SCOPE()`, `IN_SCOPE(fqn)`) |
| Config | 5 tables, 1 view | settings (thresholds, models, scope, default judges); a snapshot of the agent's versions, tools, semantic-view members and verified queries |
| Context | 5 tables | drafted personas, business rules, out-of-scope topics, question taxonomy |
| Obs | 8 views | read-only views over each agent's traces: `V_RAW_EVENTS` reads `SNOWFLAKE.LOCAL.GET_AI_OBSERVABILITY_EVENTS` per registered agent (rebuilt by `REBUILD_OBS()` on onboarding), filtered to the trace scope; no copies of traces |
| Resolve | 9 tables, 5 views, 3 procedures | which business concepts, persona and data assets each question maps to, with the embeddings used for matching |
| Ontology | 8 tables, 1 view, 6 procedures | the agent's business concepts and their relationships, proposed new concepts, review decisions |
| Judge | 8 tables, 8 views, 7 procedures, 2 functions | judge definitions and versions, scores per trace, calibration labels and results |
| Eval | 8 tables, 1 view per eval set version, 2 views, 9 procedures, plus one Cortex Agent evaluation dataset per version | eval set questions, versions and rows; linked evaluation runs, their answers and built-in scores; suggested questions. Each version is registered as `FLYWHEEL.EVDS_<agent>_V<n>` (via `SYSTEM$CREATE_EVALUATION_DATASET`) over the view `FLYWHEEL.DS_<agent>_V<n>` |
| Escalate | 2 tables, 3 views, 3 procedures | proposed eval questions from weak answers on under-tested concepts |
| Experiment | 7 tables, 1 stage, 5 procedures | experiment variants, briefs, runs, cost and frontier; stage `CONFIGS` holds the generated evaluation configs |
| Facts | 1 table, 6 dynamic tables, 2 procedures | the aggregates the app's pages read (by concept, day, run, judge) |
| Apps | 3 views, 1 semantic view, 1 Cortex Agent | `INTENT_PERF_SV` and `FLYWHEEL_ANALYST` for asking questions about the flywheel's own results; with Snowflake App Runtime (step 6c) also the app service `<YOUR_DB>_FLYWHEEL` and its artifact repository |

One install holds many agents. An account can hold many installs: one per database, or several in one database
with different `flywheel_schema` names. `python3 scripts/deploy.py --list-installs` lists them.

Your eval table (step 4) is read once to build eval set v1 and never modified.

### On your agent and semantic views: only when you run an experiment

Nothing below happens during onboarding, the loop or evaluation runs. It happens only when you click run on
**Improve** or **Experiments**:

- **Agent versions:** each variant is committed as a new version of your agent with an alias (`FW_<n>`, or
  `<round>_<name>` for lab rounds). Your default version is put back right after, so users never see a variant.
  **Promote** is the only action that changes the default version, and it asks first.
- **Semantic view copies:** a variant that edits a semantic view gets a copy next to it, named `<VIEW>_S<n>`.
  The original is never changed. Copies are recorded in `FLYWHEEL.SV_COPIES`.
- **Evaluation runs:** each run is a Cortex Agent evaluation run (`EXECUTE_AI_EVALUATION`) on the agent. Its results
  land in Snowflake's AI observability tables like any other evaluation.

Teardown (`scripts/teardown.py`) removes the flywheel schema. It does not delete experiment agent versions or
semantic-view copies: `--experiment-aliases` lists the `FW_*` versions so you can drop them by hand.

### Compute and credits

- The warehouse in `config/env.yaml` runs every procedure, task and dynamic table.
- **Cortex AI functions** (`AI_COMPLETE`, `AI_EMBED`, `AI_CLASSIFY`) run on `claude-sonnet-4-6` and
  `snowflake-arctic-embed-l-v2.0`. They draft concepts, judge answers and resolve questions.
- **Cortex Code** (`SNOWFLAKE.CORTEX.AGENT_RUN`) runs only when you click Draft expected answer, Draft questions or
  Improve suggestions.
- **Evaluation runs** call your agent once per question.

## Removing it

`python3 scripts/teardown.py --yes` drops the flywheel schema, and only if it is tagged as an install. It never drops
the database, the agent or your data schemas. `--agent <fqn>` removes one agent's rows and keeps the install.

## Upgrading from the multi-schema layout

Earlier versions created 12 schemas (CONTROL, CONFIG, CONTEXT, OBS, RESOLVE, ONTOLOGY, JUDGE, ESCALATE, EVAL,
EXPERIMENT, FACTS, APPS). They are not migrated; the deploy warns when it finds them. Keep them or drop them, deploy
the new install, and add each agent again.
