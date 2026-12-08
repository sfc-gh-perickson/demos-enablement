# Cost controls and generalization: findings (deferred work)

These findings come from a read-only code review on 2026-12-07. Line numbers refer to that revision. The fixes below
have **not** been implemented yet.

## 1. Cost controls

### What exists today
- **Row caps per step** in `CONFIG.SETTINGS`:
  - `loop_resolve_max`: 200 sources per run, with 2 LLM calls each (extract + rerank).
  - `loop_judge_max`: 100 traces per judge per run. There are 3 default judges, so up to 300 calls.
  - `discovery_pool_max`: 2000 spans fed into clustering.
- **Incremental processing** in resolve, judges, personas and span embeddings: a `NOT EXISTS` check against already
  processed ids, plus `CONTROL.WATERMARKS`.
- **Manual-only expensive paths**:
  - suggest (`run_loop.py --steps suggest`)
  - experiments (`--experiment`)
  - calibration / `AI_FUNCTION_OPTIMIZATION` (budget preset, limited samples)
  - the simulator
- **The loop task DAG is created suspended.** If resumed, it runs every 6h (`sql/11_loop_task.sql.j2:82-110`).
- **Spend tracking covers only the target agent's eval runs:** `EXPERIMENT.RUN_COST`, built from
  `CORTEX_AGENT_USAGE_HISTORY`.

### Gaps

| # | Gap | Where | Impact |
|---|---|---|---|
| 1 | No budget, credit ceiling, resource monitor or `QUERY_TAG` anywhere | repo-wide | The flywheel's own AI spend can't be capped or even attributed |
| 2 | **Mining re-drafts every cluster on every run.** It deletes all `proposed`/`folded` rows, then makes 2× `AI_COMPLETE` calls (draft + LLM judge) per cluster with ≥ `min_cluster_size` members. Each prompt carries up to 5k chars of concept catalog. There is no cap on cluster count. | `sql/04_mine.sql.j2:239-270` | The biggest recurring LLM cost, and it is paid again even when the clusters haven't changed |
| 3 | Mining dedup re-embeds proposal names inline | `04_mine:298,342` | Small, but repeated |
| 4 | Clustering is O(n²) in a Python proc | `04_mine:121+` | Bounded only by `discovery_pool_max` (warehouse cost) |
| 5 | `TAG_QUESTIONS`: 3× `AI_CLASSIFY` per eval question with no LIMIT; `REFRESH=TRUE` re-tags all of them | `sql/14_personas.sql.j2:91-96` | Large eval sets get expensive on refresh |
| 6 | Bootstrap concept-embedding MERGE re-embeds every matched concept | `sql/01_bootstrap.sql.j2:282-284` | Paid again on each re-bootstrap |
| 7 | `loop_persona_max` is read with a fallback of 300 but never seeded, so it can't be discovered | `11_loop_task:32` | — |
| 8 | Dynamic tables refresh around the clock even when the loop task is suspended: `CONCEPT_FRONTIER` is `REFRESH_MODE=FULL` at 1h lag; `CONCEPT_DAY` and `COVERAGE` have 1h lag | `sql/09_facts.sql.j2:154,222,275` | 24 refreshes/day regardless of new data |
| 9 | Cortex Search `APPS.INTENT_SEARCH` has 1h lag, plus serving cost | `sql/10_serve.sql.j2:125-129` | Always-on cost |
| 10 | All LLM steps default to `claude-sonnet-4-6`, with no cheaper tier for extraction or rerank | `sql/00_schemas.sql.j2:159-162` | Premium price on high-volume, low-difficulty calls |
| 11 | `RUN_LOOP` keeps running steps after an error and never checks spend between steps | `11_loop_task:58-72` | — |
| 12 | No ledger for the simulator's question-writing `AI_COMPLETE` (8k max tokens, temperature 0.9) or its `DATA_AGENT_RUN` turns | `app/sim.py:291,335` | Simulation spend is invisible |

### Recommended fixes
1. **Settings.** Seed these:
   - `ai_budget_credits_day` (null means off)
   - `mine_max_clusters` (e.g. 25)
   - `loop_persona_max` (300)
   - `tag_max`
   - optional `rerank_model`, plus a documented cheaper `extract_model` choice
2. **Incremental mining:**
   - Give each cluster a stable signature: a hash of its sorted member span ids, or of its nearest existing proposal.
   - Redraft only clusters that are new or whose membership changed by more than X%, and keep the existing proposals.
   - Cap redrafts at `mine_max_clusters`, ordered by failure lift × size.
   - Store proposal-name embeddings in a column instead of recomputing them inline.
3. **Attribution.** In `RUN_LOOP` and each step proc, run
   `ALTER SESSION SET QUERY_TAG = 'flywheel:<agent>:<step>'`. Then add a view `CONTROL.V_AI_SPEND` over
   `SNOWFLAKE.ACCOUNT_USAGE.CORTEX_FUNCTIONS_QUERY_USAGE_HISTORY` (or `CORTEX_AISQL_USAGE_HISTORY`) joined to
   `QUERY_HISTORY` on the tag, giving credits per agent, step and day. ACCOUNT_USAGE lags by up to ~45 min–3h, which is
   fine for a daily budget.
4. **Budget gate.** Before each LLM step, `RUN_LOOP` compares today's `V_AI_SPEND` with `ai_budget_credits_day`. If the
   budget is exceeded, it skips the step and logs `SKIPPED_BUDGET` in `CONTROL.LOOP_RUNS`.
5. **Caps and incrementality:** add a `LIMIT` to `TAG_QUESTIONS`, and have the bootstrap embed only concepts whose text
   changed (compare with a stored hash).
6. **Facts cadence:**
   - Move `CONCEPT_DAY`, `COVERAGE` and `CONCEPT_FRONTIER` to `TARGET_LAG = DOWNSTREAM`, or to a configurable lag, and
     let `FACTS.REFRESH` at the end of the loop drive them.
   - Make `CONCEPT_FRONTIER` incremental if possible.
   - Make the Cortex Search lag configurable (e.g. 6h, matching the loop).
7. **Warehouse guardrail:** add an optional `CREATE RESOURCE MONITOR` block for `FLYWHEEL_WH` in
   `scripts/setup_account.sql`. Note that a resource monitor caps warehouse credits only, not serverless AI function
   credits, which is why item 4 is needed.
8. **UI:** show plain spend numbers (credits per step per day, from `V_AI_SPEND`) on How it works / Overview, with no
   composite score.

## 3. Generalization to new customer accounts

### What already generalizes
- Agent FQNs are templated and validated (`scripts/sf.py:54-60`), and every table is keyed by `AGENT_ID`.
- The DDL is idempotent (`IF NOT EXISTS`, `ADD COLUMN IF NOT EXISTS`), and the settings MERGE never overwrites
  existing values.
- No demo agent names appear in code.

### Gaps

| # | Gap | Where |
|---|---|---|
| 1 | The model fallback `claude-sonnet-4-6` is a literal in about 15 places | SQL: `03_resolve:56-57`, `04_mine:71,189,292`, `05_judges:483`, `07b:155,403`, `08_experiment:161`, `12_suggest:63`, `01_bootstrap:158,274`, `16_onboard:45,50`; UI: `Judges.jsx:137` (the Python call sites are being centralized in the simplification track) |
| 2 | Region-limited models: setup doesn't verify that the configured models are available or suggest a fallback (cross-region inference / allowlist is only mentioned in a comment) | `scripts/setup_account.sql:44-46`, `16_onboard` |
| 3 | The Improve page's Cortex Code model list is hardcoded | `app/improve.py:19` |
| 4 | `READ UNREDACTED AI OBSERVABILITY EVENTS TABLE ON ACCOUNT` is account-wide: it exposes every agent's question and answer text | `setup_account.sql:50` |
| 5 | `MODIFY ON AGENT` is granted by default, even though its comment says it is optional | `setup_account.sql:57` |
| 6 | Account-level `CREATE DATABASE` and `EXECUTE TASK` are always requested; installing into an existing database needs a manual `CREATE SCHEMA` grant | `setup_account.sql:37,39` |
| 7 | `CREATE SEMANTIC VIEW` and `SELECT ON ALL/FUTURE TABLES` are requested in the customer's data schema, and only a single SV schema is supported | `setup_account.sql:18-19,62-70` |
| 8 | The reader-role grants on flywheel tables are commented out, so they must be run by hand after deploy | `setup_account.sql:72-76` |
| 9 | Agent-shape assumptions: drafting prompts and executed-SQL ground truth assume Cortex Analyst + semantic views. Search-only or custom-tool agents onboard, but get far less out of the ontology and eval drafting. | `01_bootstrap:103-131,180,249` |
| 10 | The eval table must match the native evaluation shape: `INPUT_QUERY`, plus `GROUND_TRUTH` as an OBJECT containing `ground_truth_output` | `16_onboard:151` |
| 11 | Internal demo results (REVENUE_ASSISTANT / CONTEXT_EVAL_DEMO) appear in the customer-facing README | `README.md` "Current state" section |
| 12 | Native App packaging is a poor fit: it can't easily get unredacted observability access, MODIFY on consumer agents, or create SVs in consumer schemas | — |

### Recommended fixes
1. **One model default.**
   - Remove the SQL and JSX literals.
   - Every procedure reads `CONFIG.V_SETTINGS`. Settings are always seeded at deploy, so a missing key should be a
     hard error, not a silent fallback.
   - The UI reads models from `/api/settings`.
   - Move the `improve.py` model list into `CONFIG.SETTINGS` (`coco_models`).
2. **Model probe in `SETUP_CHECK`.** Make one tiny `AI_COMPLETE` call per configured model and one `AI_EMBED` call. On
   failure, suggest `ALTER ACCOUNT SET CORTEX_ENABLED_CROSS_REGION = 'ANY_REGION'` or an available model.
3. **Setup profiles in `setup_account.sql`:**
   - **trial**: pre-created database (no `CREATE DATABASE ON ACCOUNT`), no `MODIFY`, no `CREATE SEMANTIC VIEW`.
     Experiments are disabled, and the UI hides them when `MODIFY` is missing.
   - **full**: today's grants.
   - **Optional blocks** for the existing-database `CREATE SCHEMA` grant, the reader grants (using `FUTURE` grants, so
     they can run before deploy), and a list of SV schemas instead of one.
   - **Documentation:** state plainly that unredacted observability access is account-wide.
4. **Agent shapes.** Have the bootstrap classify each agent: `analyst`, `search`, `custom`, or `mixed`. For
   non-Analyst agents, skip the SV-member ontology layer and executed-SQL ground truth, and say so in Check setup,
   rather than producing a thin ontology silently.
5. **Eval table adapter.** Accept a column mapping (`question_col`, `answer_col`) in settings, and build the
   `GROUND_TRUTH` OBJECT in a view, so customers don't have to reshape their table with a CTAS.
6. **README.** Move the "Current state on REVENUE_ASSISTANT" section into an internal doc.
