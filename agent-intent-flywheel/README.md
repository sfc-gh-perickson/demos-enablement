# Agent Intent Ontology Flywheel

Point it at any Cortex Agent. It builds an ontology of the concepts the agent needs to understand, maps every production
request to those concepts (several per request), and links each concept to the traces that ask about it, the concepts
(semantic views, tools) that answer it, and the eval rows that test it. A heatmap shows how each concept performs per
agent version, and concepts that production uses but evals miss get suggested eval questions with executed-SQL ground
truth. Every question is also attributed to the persona who asked it, so eval coverage is visible per kind of user, and
reference-free judges (calibrated against ground truth or your own labels) score every answer without an expected answer.

```
         simulate (app button)            GET_AI_OBSERVABILITY_EVENTS (per agent) <- system of record
   persona x topic x concept questions ─────────────►  traces, steps, feedback, eval scores
                                                              │  (V_* views, no copies)
   ┌──────────────────────────────────────────────────────────┼───────────────────────────────┐
   │ RESOLVE   N intents per trace -> embeddings -> rerank -> CONCEPT_MAP (many-to-many)         │
   │ PERSONAS  who asked each trace (sim > user map > AI_CLASSIFY) + eval-question tags            │
   │ JUDGE     Tier B reference-free judges (informed context) -> SCORES; calibrate -> FROZEN       │
   │ ONTOLOGY  unresolved / low-confidence pool -> clusters -> PROPOSED_CONCEPTS (failure lift)     │
   │ SUGGEST   uncovered / weak concepts x prod traces -> drafted eval question -> accept         │
   │ ESCALATE  frozen-judge failures x low eval coverage -> drafted eval row -> approve            │
   │ EVAL      DATASET_VERSIONS (literal ground truth, registered evaluation datasets)             │
   │ EXPERIMENT briefs -> variant patch -> new agent version + alias -> eval -> cost -> frontier    │
   │ FACTS     Dynamic Tables by concept (volume, bands, friction, cost, coverage, drift)          │
   │ APPS      INTENT_PERF_SV, INTENT_SEARCH, FLYWHEEL_ANALYST agent                               │
   └──────────────────────────────────────────────────────────────────────────────────────────┘
   React app: How it works · 1 Personas · 2 Simulate · 3 Ontology · 4 Judges · 5 Production
                  · 6 Configure Evaluation · 7 Evaluation Results · 8 Improve · 9 Experiments · Traces
```

## The app

A sidebar toggle scopes every page to **Production** (the agent's prod alias, `FLYWHEEL.AGENTS.PROD_ALIAS`) or **All versions**
(every alias, including V0..Vn and experiment aliases). It is sent as `?versions=prod|all` on every API call.

**What actually answered** comes from `FLYWHEEL.TRACE_ASSETS` (`sql/13_assets.sql.j2`, loop step `assets`). It is
deterministic, with no LLM, and parses each trace's tool spans into:
- the semantic view Cortex Analyst used
- the SV metrics, dimensions and facts in the generated SQL. A member matches when its columns are projected in Analyst's
  `__table` CTEs, and for metrics, when its filter literals also appear.
- base tables
- the verified query used
- glossary lookups the agent itself made (`SYSTEM$GET_GLOSSARY_TERM`), if any
- Cortex Sense queries
- charts

Concepts link to assets through the traces they share. The concept panel's "Answered by, in practice" lists each asset with
its share of the concept's traces and eval correctness when used. It also flags when a concept never used its declared binding.

### The story, step by step

The sidebar follows one loop. **How it works** shows it with live numbers per step and calls out the weakest one.

| Step | Page | Shows |
|---|---|---|
| 0 | **How it works** | The loop: who asks → what about → is it tested → how answers score with no expected answer → what to add next → can the judges be trusted. Each card links to its page; the weakest step is highlighted. "Follow one question" traces one production question from its persona to the gap it exposes. |
| 1 | **Personas** | Persona cards (role, success signal, data literacy, stakes, vocabulary), editable. The **persona × question type** (or topic) matrix: per cell, questions asked in production, questions in the eval set, judged correct. Red = asked, not in the eval set. A cell shows its questions (each opens the trace) and writes an eval question in that persona's voice. **Who is who** maps Snowflake users to personas; **Boundaries** confirms business rules and out-of-scope topics. |
| 2 | **Simulate** | Send questions in each persona's voice (choose the persona mix and the kinds of question), some with a known failure planted; run the loop; **Did the flywheel read them right?** compares planted with found concepts; **Agent setup** lists versions, tools and settings. |
| 3 | **Ontology** | Diagram / graph / tree of data → concepts. The concept panel adds **Who asks** (production questions by persona). **Proposed concepts** (mined from questions no concept matched) are approved here. |
| 4 | **Judges** | **Rubrics**: live editor, try on traces, align with labels (measure, optimize with AI Function Studio, use a rewrite). **Label traces**: score every judge on one full trace. |
| 5 | **Production** | Are we answering production well? Every production answer scored by the reference-free judges (no expected answer): judged correct overall, per judge (with whether the judge is trusted), per concept next to how many eval questions test it, per persona, per day. Click a concept or persona for its questions, worst first. |
| 6 | **Configure Evaluation** (review queue) | (1) Production questions judged not correct on concepts with at most `under_tested_max` (default 2) eval-set questions → **Draft eval question** (the question as asked, expected answer from the governed SQL via `FLYWHEEL.DRAFT_ROW`) or **Not a gap**. (2) Drafts (also from Personas cells and **Draft questions for untested concepts**) → **Approve / Reject**. (3) Approved → **Create vN+1 and run on production**: `FLYWHEEL.ACCEPT_SUGGESTIONS` publishes the existing questions plus the approved ones as the next eval-set version, then `FLYWHEEL.START_EVAL` runs it on the production alias. Rows escalated by trusted judges appear here too. |
| 7 | **Evaluation Results** | Eval results by concept per agent version (pass = answer correctness ≥ `correct_threshold`), filterable to one persona's questions. |
| 8 | **Improve** | Evidence for the weakest concepts and suggested fixes (`app/improve.py`). |
| 9 | **Experiments** | Lab rounds: create variants, launch evals, promote / export / roll back, tear down (`app/improve.py`). |
| – | **Traces** | Trace explorer: each request with all of its concepts. |

The old Lab pages are gone: calibration lives in Judges, proposed concepts in Ontology, escalations in the Review queue,
personas / rules / out-of-scope in Personas, versions / tools / settings and resolver accuracy in Simulate. Ask and the
old monitor / coverage / ontology-graph APIs were removed; production monitoring is step 5.

Code layout: `app/server.py` creates the app and registers route modules from `app/routes/` (agents, evalset, ontology,
traces, judges, personas, production, review, simulate), plus `improve.py` and `evalconfig.py`. Shared connection and
query helpers live in `app/common.py`; every settings read goes through `app/settings.py`.

### Who asked: personas
- `FLYWHEEL.TRACE_PERSONA` (loop step `personas`, `FLYWHEEL.ATTRIBUTE_PERSONAS`): one row per trace. `METHOD` = `SIM`
  (simulator truth) > `USER_MAP` (`FLYWHEEL.USER_PERSONAS`, Snowflake user → persona, set on the Personas page) >
  `INFERRED` (`AI_CLASSIFY` of the question against the persona cards). Inferred personas are always labelled as such.
  Production questions also get a topic (`FLYWHEEL.TAXONOMY`).
- `FLYWHEEL.QUESTION_TAGS` (loop step `tag_questions`, `FLYWHEEL.TAG_QUESTIONS`): persona, question type and topic of each
  eval-set question, by `AI_CLASSIFY` over the agent's own lists.
- The question-type axis is the agent's `intent_type` concepts (Lookup, Trend, Compare, ...), the same ones traces resolve to.
- Judges can use a `{{persona}}` slot (`FLYWHEEL.V_TRACE_PERSONA_CARD`): the asker's card, for rubrics that depend on who asked.

Generate suggestions from the CLI with `python3 scripts/run_loop.py --steps suggest` (not in the default loop because it calls the LLM per concept).

## Design rules

- **Config means pointing at an agent.** `config/env.yaml` needs one thing, `agent` (FQN). `FLYWHEEL.BOOTSTRAP_AGENT`
  introspects versions, tools, semantic views and VQRs into config tables. It drafts personas, taxonomy, business rules
  and out-of-scope topics into context tables (status `drafted` until confirmed in the app), and seeds a three-layer
  ontology: **business** (metric/entity), **intent_type** (lookup, trend, compare, ...) and **capability** (tool or
  data path). Tunables live in `FLYWHEEL.SETTINGS` (`'*'` is the global default; an agent row overrides it).
- **Events are the system of record.** The `V_*` trace views hold no copies. Derived tables store ids plus derived values and
  advance incrementally through `FLYWHEEL.WATERMARKS`.
- **Many-to-many everywhere.** One trace yields N intent candidates, and each candidate maps to 0..K concepts across
  layers (`FLYWHEEL.CONCEPT_MAP`, keyed by agent, source, source_id, candidate_id and concept_id). Facts count a trace
  once per concept. Totals come from per-trace tables (`FLYWHEEL.V_TRAFFIC_DAY`), never from summing concepts.
- **Table-native.** Personas, questions, rules, judges, labels, reviews and variants are all rows, not files.
- **Append-only on the target agent.** Experiments add new versions with `FW_<n>` aliases. They never move existing
  aliases, re-pin `DEFAULT` to its previous value after a commit, and refuse to run while someone has an uncommitted
  LIVE version.

## Install

Requirements: a connection in `~/.snowflake/connections.toml` or `config.toml` (the scripts use
`snowflake-connector-python`; the `snow` CLI is only needed for `snow app deploy`), Python 3.11+
(`pip install -r requirements.txt`), Node 20+ for the web app, and a role with `MONITOR` on the agents (traces are read
per agent through `SNOWFLAKE.LOCAL.GET_AI_OBSERVABILITY_EVENTS`) and `CREATE SCHEMA` on their database.

An install is **one schema** (`flywheel_schema` / `FLYWHEEL_SCHEMA` / `--schema`, default `FLYWHEEL`) in the database
where the agents live (`flywheel_db` / `FLYWHEEL_DB` / `--db`, default the agent's database). The database must exist;
the deploy never creates one. An install onboards agents of its database only, or of one schema with
`--scope-schema` (stored in `FLYWHEEL.META` key `scope`; `SCOPE()` / `IN_SCOPE(fqn)`). It holds many agents; an
account holds many installs (one per database, or several in one database under different schema names).

```bash
# 1. point at an agent
vi config/env.yaml                        # connection, role, warehouse, flywheel_db [, flywheel_schema, scope_schema, agent]

# 2. deploy everything (templates sql/00..16 run in order; bootstrap introspects the agent)
python3 scripts/deploy.py
python3 scripts/deploy.py --check         # render + reachability check only
python3 scripts/deploy.py --agent DB.SCH.AGENT2   # add a second agent (same database) to the same install
python3 scripts/deploy.py --list-installs # installs visible to this role (schemas with COMMENT 'agent-flywheel...')
python3 scripts/deploy.py --resume        # skip templates unchanged since the last deploy (FLYWHEEL.META)
python3 scripts/deploy.py --emit install.sql   # one rendered script, runnable from a Snowsight worksheet
python3 scripts/deploy.py --emit-app-yml  # write name (<DB>_FLYWHEEL[_<SCHEMA>]) / database / schema / warehouse into app.yml

# 3. seed eval v1 (copies the agent's existing EVALS.EVAL_SET read-only if present, plus generated rows with
#    executed-SQL ground truth) and register it as an evaluation dataset
CALL <DB>.FLYWHEEL.SEED_V1('<agent fqn>', 8);   -- in any SQL client

# 4. app
cd app/web && npm install && npm run build && cd ../..
python3 app/server.py                     # http://localhost:9000

# 5. loop (derived steps on demand; the same thing the app's Run loop button does)
python3 scripts/run_loop.py               # resolve, judge, mine, link_runs, escalate, facts, experiment_compute
python3 scripts/run_loop.py --calibrate   # + judge calibration report
python3 scripts/run_loop.py --experiment 2   # + brief 2 failing concepts, create variants, start evals
```

To remove an install: `python3 scripts/teardown.py --yes` drops the flywheel schema (only if tagged as an install),
never the database or the agent; `--agent <fqn>` removes one agent's rows instead.
`--experiment-aliases` lists the `FW_*` versions it created so you can drop them by hand.

## Fresh account: only the agent exists

Everything else (the flywheel schema, judges, eval set, schedule) is created by the flywheel; the agent's database must exist. Agent
observability and existing Cortex evaluation runs are used when present; neither is required to start.

1. **Account setup (once, as ACCOUNTADMIN).** Generate the setup script with
   `FLYWHEEL_ROLE=SYSADMIN python3 scripts/deploy.py --emit-setup setup.sql [--experiments]` (it fills in
   `scripts/setup_account.sql` from `config/env.yaml` and the agents) and run it. It creates
   `<DB>_FLYWHEEL_ADMIN` (owns and runs the app, deploy, loop; deploy the app as this role), `<DB>_FLYWHEEL_READER`
   (SELECT only, for Cortex Code and SQL drafting) and `<DB>_FLYWHEEL_USER` (opens the app),
   creates the flywheel schema, and grants `USAGE, CREATE SCHEMA` on the database, a warehouse, `EXECUTE TASK` and
   unredacted AI observability read (account level), `SNOWFLAKE.CORTEX_USER`, `USAGE`/`MONITOR` on all and future
   agents in the agent schema (`MODIFY`, added only with `--experiments`, is needed only for experiments), and `SELECT` on the semantic
   views and tables. Optional: `IMPORTED PRIVILEGES` on the `SNOWFLAKE` database fills the cost columns
   (`ACCOUNT_USAGE.CORTEX_AGENT_USAGE_HISTORY`, read by `09_facts`); the script doesn't grant it.
2. **Configure.** `cp config/env.example.yaml config/env.yaml` and set `connection`, `role: <DB>_FLYWHEEL_ADMIN`, `warehouse`,
   `flywheel_db`. Leave `agent` empty.
3. **Deploy the flywheel with no agent.** `python3 scripts/deploy.py --no-agent` builds the flywheel schema's tables,
   procedures and views (`--no-agent` ignores any `agent:` in `env.yaml`). `--check --no-agent` renders the templates without changing anything.
4. **Start the app.** `cd app/web && npm install && npm run build && cd ../.. && python3 app/server.py`, then open
   http://localhost:9000. The app requires `FLYWHEEL_DB` (or `flywheel_db`) and shows the install `DB.SCHEMA` in the
   sidebar. With no agent registered it opens on **Add your first agent**.
5. **Add the agent.** Pick one of the unregistered agents in scope (or enter `DATABASE.SCHEMA.AGENT_NAME`) and click
   **Check setup**: a read-only checklist covers the install scope (agents outside it are rejected), the agent and its aliases, semantic views, models, observability, traces, existing eval runs, with
   a fix for anything missing. Then **Add agent**, which runs `FLYWHEEL.ONBOARD_AGENT` step by step:
   bootstrap (versions, tools, semantic views; drafted personas, rules and business concepts) → settings → default
   judges → scheduled loop (created suspended) → link existing Cortex evaluation runs → eval set v1 (generated questions
   with expected answers from the governed SQL, if the agent has none) → process existing traces.
6. **Use it.** Simulate sends questions to the agent; their traces appear 1–2 minutes later (agent observability must be
   recording) and the loop judges and mines them. Then Configure Evaluation, Evaluation Results, Improve and Experiments.

`python3 scripts/deploy.py --agent DB.SCHEMA.AGENT` still onboards an agent at deploy time. Every table is keyed by
`AGENT_ID`, so agents share the install, and each agent gets its own suspended loop DAG `FLYWHEEL.<AGENT_NAME>_LOOP_ROOT`
(created by `FLYWHEEL.CREATE_LOOP_TASK`). The app exposes the install at `GET /api/install` and
its in-scope agents at `GET /api/install/agents`.

### Upgrading from the multi-schema layout

The old 12 schemas (CONTROL, CONFIG, CONTEXT, OBS, RESOLVE, ONTOLOGY, JUDGE, ESCALATE, EVAL, EXPERIMENT, FACTS, APPS)
are not migrated; the deploy warns when it finds them. Keep or drop them, deploy fresh, and re-onboard the agents.

## Layers

Everything lives in one schema, `<DB>.FLYWHEEL`. Objects by area:

| Area | What lives there | Key objects |
| --- | --- | --- |
| Control | agents, watermarks, sim truth, loop log, install record | `AGENTS`, `META`, `BOOTSTRAP_AGENT`, `RUN_LOOP`, `SIM_RUNS`, `LOOP_RUNS`, loop task DAG |
| Config | introspected agent config, tunables | `AGENT_VERSIONS`, `TOOLS`, `SV_MEMBERS`, `VQRS`, `SETTINGS` / `V_SETTINGS` |
| Context | drafted -> confirmed context | `PERSONAS`, `TAXONOMY`, `BUSINESS_RULES`, `OUT_OF_SCOPE` |
| Ontology | three-layer concepts, mining | `CONCEPTS`, `CONCEPT_LINKS`, `CONCEPT_EMB`, `PROPOSED_CONCEPTS`, `REVIEWS`, `MINE_CONCEPTS` |
| Obs | views over events | `V_RAW_EVENTS` (rebuilt by `REBUILD_OBS()`), `V_TRACES`, `V_TRACE_STEPS`, `V_FEEDBACK`, `V_REPHRASES`, `V_EVAL_SCORES`, `V_SIM_TRUTH` |
| Resolve | intents -> concepts | `INTENT_CANDIDATES`, `CONCEPT_MAP`, `RESOLVE_INTENTS`, `V_RESOLVER_ACCURACY_SUMMARY` |
| Judge | reference-free judges | `METRICS`, `JUDGE_VERSIONS`, `SCORES`, `CAL_LABELS`, `CAL_RESULTS`, `SCORE_TRACES`, `CALIBRATE` |
| Escalate | prod failure -> eval row | `V_CONCEPT_HEALTH`, `V_CANDIDATES`, `QUEUE`, `LINEAGE`, `PROPOSE`, `APPROVE`, `REJECT` |
| Eval | versioned datasets, runs | `QUESTIONS`, `DATASET_VERSIONS`, `DATASET_ROWS`, `RUNS`, `RUN_RESULTS`, `RUN_SCORES`, `DRAFT_ROW`, `PUBLISH_VERSION` |
| Experiment | variants and frontier | `BRIEFS`, `VARIANTS`, `RUN_COST`, `FRONTIER`, `DRAFT_BRIEFS`, `RUN_VARIANTS`, `COMPUTE` |
| Facts | Dynamic Tables by concept | `TRACE_BASE`, `TRACE_CONCEPT`, `CONCEPT_DAY`, `EVAL_CONCEPT`, `COVERAGE`, `CONCEPT_FRONTIER` |
| Apps | serving | `INTENT_PERF_SV`, `INTENT_SEARCH`, `FLYWHEEL_ANALYST` |

### Judges and the freeze gate

- **Tier A** metrics are Snowflake's built-in eval metrics (answer correctness, logical consistency, tool selection
  and execution). They run only on eval runs and need ground truth.
- **Tier B** metrics are our reference-free judges, scored on every trace: `answer_correctness_rf`,
  `tool_selection_rf`, `tool_execution_rf`, `groundedness`, `business_rules_rf` and `scope_refusal`, plus any judge
  added in the app. Each scores on the 0 / 0.33 / 0.67 / 1 bands, the same scale the built-in Tier A metrics report.
- Judges get **informed context**: the trace's own version instructions and tools, the outline of the semantic views
  those tools use, the business rules and out-of-scope list, and the full step trace (plan, tool arguments, SQL,
  results). Thin-context judges failed calibration in earlier work.
- Prompts use the same `{{input}}` / `{{output}}` / `{{tool_info}}` slots as native Cortex Agent evaluation custom
  metrics. The informed-context slots follow the same syntax: `{{instructions}}`, `{{tools}}`, `{{sv_outline}}`,
  `{{rules}}`, `{{out_of_scope}}`, `{{missing_fields}}`.
- `FLYWHEEL.CALIBRATE` compares each judge with labels. Human labels come from the app; Tier A labels apply only where a
  true analog exists (`answer_correctness_rf` against `answer_correctness`, the tool judges against the built-in tool
  metrics). It reports quadratic-weighted kappa, exact-band agreement, Spearman, MAE and bias on a deterministic
  holdout split.
- The **freeze gate** is kappa >= 0.6, exact-band agreement >= 0.6 and at least 10 holdout labels (lowered from 0.8: on four bands 0.8 exact was far stricter than kappa 0.6 and decided the gate on its own). Only FROZEN judges may
  mark a trace low-band for escalation. The app labels unfrozen scores as indicative.

### Editing judges live (e.g. building a rubric with a customer)
1. **Judges** page: pick a judge or **+ New judge**. Write the checks and one anchor per band (1 / 0.67 / 0.33 / 0),
   and tick the context the judge sees. Seeded judges open in the same form, read from their prompt; **Edit raw
   prompt** is there for anything the form can't express.
2. **Try the draft** on 3–20 production or eval traces (lowest saved scores first). Nothing is written; you see the
   draft's score and reason next to the saved judge's and your own labels.
3. **Save as vN**: a new CANDIDATE row in `FLYWHEEL.JUDGE_VERSIONS` with the rubric in `RUBRIC`; earlier versions are
   never edited. The newest non-retired version scores traces; **Retire** falls back to the previous one.
4. **Score traces with vN** (`FLYWHEEL.SCORE_TRACES`, up to 50 newest unscored), then refresh facts
   (`run_loop.py --steps facts`) so the heatmap and concept panel show it.
5. **Check it against ground truth** (editor): judges with a built-in counterpart (answer correctness, tool selection,
   tool execution) use the built-in eval scores on eval runs as reference labels, so they calibrate without hand
   labels. **Try the draft → with ground truth** samples eval answers from wrong to right; **Calibrate vN** scores up
   to N of those answers (held-out first, AI cost capped) and reports κ and same-band agreement.
   `FLYWHEEL.V_EVAL_SCORES` reads the tool metrics' score from their explanation text, since they carry no `normalized_score`.
6. **Optimize vN** (editor): the AI Function Studio alignment loop from the eval-rubric-builder skill. The version in
   use becomes an AI function `FLYWHEEL.JF_<agent>_<metric>_<ts>` (one `AI_COMPLETE`, judge model pinned, one argument
   per prompt slot); up to 40 labels per split (ground truth and yours, spread across the bands) become train and
   held-out datasets; an `AI_FUNCTION_OPTIMIZATION` experiment (GEPA, prompt only, `quality_first`) scores
   candidates with `FLYWHEEL.JUDGE_AGREEMENT` (1 same band, 0.5 one band off, feedback names the direction of the miss).
   The editor shows held-out agreement of the current prompt vs the best rewrites, a prompt diff, and
   **Use this prompt**, which saves it as a new candidate version. Runs are tracked in `FLYWHEEL.OPTIMIZATIONS`.
   Optimization tunes wording against the labels; it cannot add information the judge does not see.
   - **Sizes** are set per run: training labels (default 60, balanced over the bands as far as thin bands allow; the
     optimizer learns from half and validates rewrites on the other half) and held-out labels (default all, natural
     mix, studio limit 1,000). The card shows the labels per band and the average tokens per example.
   - Each rewrite scored on held-out labels shows κ, same-score share, **MAE** and lean, computed from the run's
     per-row `eval_detail.json`; **Use** saves the rewrite and measures it again on up to 60 held-out labels.
   - **Scoring metric:** new experiments use `FLYWHEEL.JUDGE_AGREEMENT_V2`, per row `1 − |judge − label|` on the judge's
     raw number, so the studio score is exactly 1 − MAE; feedback names the direction and the distance in bands.
     Older experiments used `JUDGE_AGREEMENT` (1 / ½ / 0 per row); the run header says which.
   - **Rewrites that change SQL:** AI Function Studio may rewrite the whole function body, not only the prompt. Invalid
     bodies (e.g. Snowflake Scripting `DECLARE … BEGIN`, error 602001 for VARIANT returns) are dropped by the optimizer
     and shown as such. Bodies that wrap the AI_COMPLETE call in extra SQL (e.g. a `CASE` remapping the score) cannot
     become a judge prompt: they offer **Use its prompt only**, which saves the prompt text and re-measures it.
   - **No ground truth** (groundedness, business rules, scope, or a new judge without a built-in counterpart): the
     labels come only from Judges → Label traces. Each labeled trace lands in training or held-out at random, so ~50
     labels give the 16 / 8 minimum; the card says how many are missing.
7. Judges → **Label traces**: read the full trace, give every judge your own score (the judge's score stays hidden until
   you do, so it does not anchor you), save and move to the next. **Calibrate** compares the active version with the
   labels and freezes it when it passes the gate.

Seeded judges that nobody edited follow template changes as a new version on deploy (`FLYWHEEL.SEED_JUDGES`); judges
edited in the app and frozen judges are never touched.

### One eval set per agent, versioned

Every eval number in the app comes from one place (`eval_set_status` in `app/server.py`):

- **One base table.** `FLYWHEEL.SETTINGS.eval_set_source` names one table (`INPUT_QUERY`, `GROUND_TRUTH`). `FLYWHEEL.SEED_V1`
  copies it into eval set **v1**. Later versions are v1 plus questions approved in the Review queue
  (`FLYWHEEL.ACCEPT_SUGGESTIONS` -> `FLYWHEEL.PUBLISH_VERSION`). Rows are never edited in place.
- **Only complete runs count.** `FLYWHEEL.LINK_RUNS` matches run records to eval-set questions by question text, and marks a
  run as a run of vN (`FLYWHEEL.RUNS.DATASET_VERSION`, `COVERED`) only when it answered every question of vN. Runs over other
  question sets are kept but not counted ("older runs used other question sets").
- **Per agent version** the app uses its latest complete run of the newest eval-set version it ran. If production has not
  run the current version, the app says so and offers **Run eval set vN on production** (`POST /api/eval-set/run`, which
  calls `FLYWHEEL.START_EVAL`). **Check for results** re-runs `FLYWHEEL.LINK_RUNS`.
- **Per concept**: "K of the N questions in eval set vN are about this concept; X of K correct on production." A question
  can be about several concepts. Correct = built-in `answer_correctness` >= `correct_threshold` (default 0.6, so the
  0.67 "mostly right" judge band passes).
- `FLYWHEEL.RESET_EVAL_SET(agent)` removes the flywheel-owned eval set (questions, versions, rows, eval-row concept mappings,
  run links) so v1 can be rebuilt from a different base table. Source tables, traces and scores are untouched.

### Escalation to eval datasets

`FLYWHEEL.V_CANDIDATES` lists concepts that have frozen-judge low-band traces and either high failure lift (judge,
rephrase and thumbs-down rate vs the agent baseline) or low eval coverage (eval share / prod share < 0.5).
`FLYWHEEL.PROPOSE` picks the worst trace per (concept, metric) cluster. `FLYWHEEL.DRAFT_ROW` then pins relative dates to
an as-of date, writes and **executes** governed SQL (aggregated answers only, with truncation detected), and writes
literal ground truth and `ground_truth_invocations`. Approving publishes one new cumulative dataset version, a view
`FLYWHEEL.DS_<agent>_V<n>` and a registered dataset `FLYWHEEL.EVDS_<agent>_V<n>`, and records lineage from trace to row to
version.

### Experiments

`DRAFT_BRIEFS` names the fix layer for the worst concepts (INSTRUCTIONS, TOOLS, SEMANTIC_VIEW, ONTOLOGY, EVAL_ONLY
or OUT_OF_SCOPE). Instruction-level fixes become a JSON merge patch over the prod spec. `RUN_VARIANTS` creates the
version and alias, starts one eval on the latest dataset, and makes sure the prod alias has a baseline on that same
dataset. `COMPUTE` joins `CORTEX_AGENT_USAGE_HISTORY` (through `FLYWHEEL.TRACE_BASE`) into `RUN_COST`, then builds the
frontier (maximize correct rate, minimize credits per request), comparing only runs on the same dataset. Each variant
runs once, so the frontier has no confidence intervals; the `NOTE` column says so. `FLYWHEEL.CONCEPT_FRONTIER` gives the
same comparison per concept.

### Why FACTS has one loop-maintained table

Dynamic Tables and Cortex Search refresh as their owner role, without secondary roles. The owner role here cannot
read the agents' AI observability events. So the loop maintains `FLYWHEEL.TRACE_BASE` (trace ids plus derived
values: alias, persona, latency, tokens, rephrase and feedback flags, billed credits; no question or answer text).
Every Dynamic Table builds on it. For the same reason, `FLYWHEEL.INTENT_SEARCH` indexes the resolver's extracted intent
text rather than raw transcripts.

## Current state on REVENUE_ASSISTANT (measured 2026-11-18)

These are the honest numbers at the time of writing. Re-read the tables for current values.

- **Judges:** no judge is frozen. `answer_correctness_rf@v1` scored kappa 0.40 and band agreement 38% against 42
  holdout Tier A labels, so it fails the gate (`FLYWHEEL.CAL_RESULTS`). The likely cause is that a reference-free judge
  cannot see the governed definition behind a number. The other Tier B metrics need human labels. Escalation stays
  off until a judge freezes; this is by design.
- **Eval v1:** 24 rows (20 copied from `CONTEXT_EVAL_DEMO.EVALS.EVAL_SET`, 4 generated with executed-SQL ground
  truth), registered as an evaluation dataset.
- **Escalation path:** tested end to end under a temporary judge freeze (propose, reject, re-propose, approve,
  publish v2 with lineage), then reverted. A first draft built ground truth from a truncated 50-row result; the
  drafter now requires aggregated SQL and flags truncation.
- **Experiment:** variant `FW_7` (VERSION$7; reinforced lookup, stage and test-account instructions) tied the prod
  alias `V4_INSTRUCTIONS` on dataset v1 at correct rate 0.71, but cost about 0.106 vs 0.098 credits per request, so
  the frontier marks it dominated (`FLYWHEEL.FRONTIER`).
- **Resolver accuracy against planted truth:** only 3 simulated traces were matched at the time of writing (mean
  precision 0.25, recall 0.5). That sample is too small to judge; run a larger simulation before quoting it
  (`FLYWHEEL.V_RESOLVER_ACCURACY_SUMMARY`).

### Where a concept link comes from
Production questions per concept can be linked two ways (both shown in the concept panel, with judged-correct counts). Eval-set numbers always use the questions written for the concept:
- **Asked in the question**: `FLYWHEEL.CONCEPT_MAP` (intents resolved from the question text, eval-row mapping, author concept hints).
- **Used to answer**: the trace's tool calls touched the concept's governed definition (`FLYWHEEL.ASSET_CONCEPT`): a
  Business Ontology term with its name or synonym, its bound semantic-view member, a metric with its name, or any member
  of the logical table of an entity concept. `FLYWHEEL.V_TRACE_CONCEPT_SOURCE` gives both per trace.
- **Both**: asked and used.

Simulated failure types are generic (clean, ambiguous term, not in the data, relative date, out of scope, rephrase, two
asks in one) and are filled from each agent's own ontology (confusable pairs, unmodeled concepts) and out-of-scope topics.
