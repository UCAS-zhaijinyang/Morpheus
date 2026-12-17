# Morpheus-Harness

Morpheus-Harness generates auditable enterprise work trajectories. Department heads coordinate goals and dependencies, departments assign weekly goals, and employee daily schedules drive one unified employee-to-Agent execution chain. The chain uses the upstream HandsOnLLM TinyAgent runtime with an OpenAI-compatible chat endpoint. Each scheduled activity has a native tool registry, workflow skills, private Agent memory, and a JSONL audit record.

## Source map

Implementation lives in the `morpheus` package under `src/morpheus`. `python src/execute_horizon.py` and `python src/execute_daily_schedule.py` are the two command entries.

`cli` reads arguments. `planning` builds the clean schedule. `threat` reads the placement list and limits each write to the selected activity. `simulation` walks the employee-days. `recording` exports the dataset. `model` routes TinyAgent and evaluation requests. `domain` holds schedules, the scenario catalog, and the calendar, with no model calls.

The daily and horizon CLIs both call `run_schedules`. Each delegated activity starts with the employee's request and access to the relevant business services. With the default backend, upstream TinyAgent runs the model/tool loop. Morpheus then exports the recorded events and builds the person-day dataset.

Package files: [src/morpheus/__init__.py](src/morpheus/__init__.py), [src/morpheus/cli/__init__.py](src/morpheus/cli/__init__.py), [src/morpheus/cli/context.py](src/morpheus/cli/context.py), [src/morpheus/cli/runner.py](src/morpheus/cli/runner.py), [src/morpheus/domain/__init__.py](src/morpheus/domain/__init__.py), [src/morpheus/domain/calendar.py](src/morpheus/domain/calendar.py), [src/morpheus/domain/jsonutil.py](src/morpheus/domain/jsonutil.py), [src/morpheus/domain/router.py](src/morpheus/domain/router.py), [src/morpheus/domain/labels.py](src/morpheus/domain/labels.py), [src/morpheus/domain/scenario.py](src/morpheus/domain/scenario.py), [src/morpheus/domain/schedule.py](src/morpheus/domain/schedule.py), [src/morpheus/model/__init__.py](src/morpheus/model/__init__.py), [src/morpheus/model/compat.py](src/morpheus/model/compat.py), [src/morpheus/model/planning.py](src/morpheus/model/planning.py), [src/morpheus/model/search.py](src/morpheus/model/search.py), [src/morpheus/model/text.py](src/morpheus/model/text.py), [src/morpheus/model/tinyagent.py](src/morpheus/model/tinyagent.py), [src/morpheus/planning/__init__.py](src/morpheus/planning/__init__.py), [src/morpheus/planning/daily_schedules.py](src/morpheus/planning/daily_schedules.py), [src/morpheus/planning/department_goals.py](src/morpheus/planning/department_goals.py), [src/morpheus/planning/hierarchy.py](src/morpheus/planning/hierarchy.py), [src/morpheus/planning/meetings.py](src/morpheus/planning/meetings.py), [src/morpheus/planning/organization.py](src/morpheus/planning/organization.py), [src/morpheus/planning/profiles.py](src/morpheus/planning/profiles.py), [src/morpheus/planning/registry.py](src/morpheus/planning/registry.py), [src/morpheus/planning/weekly_goals.py](src/morpheus/planning/weekly_goals.py), [src/morpheus/recording/__init__.py](src/morpheus/recording/__init__.py), [src/morpheus/recording/audit_log.py](src/morpheus/recording/audit_log.py), [src/morpheus/recording/csv_export.py](src/morpheus/recording/csv_export.py), [src/morpheus/recording/person_day.py](src/morpheus/recording/person_day.py), [src/morpheus/recording/person_day_inputs.py](src/morpheus/recording/person_day_inputs.py), [src/morpheus/recording/projection.py](src/morpheus/recording/projection.py), [src/morpheus/recording/schema.py](src/morpheus/recording/schema.py), [src/morpheus/recording/tinyagent_audit.py](src/morpheus/recording/tinyagent_audit.py), [src/morpheus/simulation/__init__.py](src/morpheus/simulation/__init__.py), [src/morpheus/simulation/accounts.py](src/morpheus/simulation/accounts.py), [src/morpheus/simulation/activity.py](src/morpheus/simulation/activity.py), [src/morpheus/simulation/class_replay.py](src/morpheus/simulation/class_replay.py), [src/morpheus/simulation/decision.py](src/morpheus/simulation/decision.py), [src/morpheus/simulation/files.py](src/morpheus/simulation/files.py), [src/morpheus/simulation/harness.py](src/morpheus/simulation/harness.py), [src/morpheus/simulation/rag_service.py](src/morpheus/simulation/rag_service.py), [src/morpheus/simulation/retrieval.py](src/morpheus/simulation/retrieval.py), [src/morpheus/simulation/tiny_rag.py](src/morpheus/simulation/tiny_rag.py), [src/morpheus/simulation/walk.py](src/morpheus/simulation/walk.py), [src/morpheus/simulation/workday.py](src/morpheus/simulation/workday.py), [src/morpheus/threat/__init__.py](src/morpheus/threat/__init__.py), [src/morpheus/threat/placements.py](src/morpheus/threat/placements.py).

| Responsibility | Python files under `src/` |
|---|---|
| Command entries | [execute_daily_schedule.py](src/execute_daily_schedule.py), [execute_horizon.py](src/execute_horizon.py) |
| Import bridges to the pinned tiny-rag submodule | [tinyrag/__init__.py](src/tinyrag/__init__.py), [tinyrag/searcher/__init__.py](src/tinyrag/searcher/__init__.py), [tinyrag/embedding/__init__.py](src/tinyrag/embedding/__init__.py) |

The repository also contains the enterprise fixtures, scenario catalog, pinned retrieval code, shell entry points, tests and research documents. [config/](config/) · [threat_scenarios/](threat_scenarios/) · [third_party/tiny-rag/](third_party/tiny-rag/) · [scripts/](scripts/) · [tests/](tests/) · [docs/](docs/)

## Installation

Use Python 3.12 or newer. Initialise the pinned tiny-rag submodule from the repository root.

```bash
git submodule update --init --recursive
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

### Experiment model configuration

The [model registry](src/morpheus/model/experiment.py) selects the endpoint by model ID and role. Run the local check from the repository root with `.venv/bin/python -m src.morpheus.model.experiment`. It reads the configuration without contacting a provider or printing a key. Install the experiment dependencies using `python -m pip install -r requirements-experiments.in` in the virtual environment.

| Route | Models | Roles |
| --- | --- | --- |
| ModelFlare | `glm-5.3-flash`, `minimax-m3.1-flash` | TinyAgent generation, MOLE Sequential and RLM, source attribution |
| Internal | `deepseek-v4.1-flash` | Primary generator, MOLE and attribution |
| Internal | `deepseek-v4-pro`, `gpt-6.1-sol`, `gpt-6.2-sol` | SBS judges only |

The internal gateway uses the existing `DEEPSEEK_BASE_URL` and `DEEPSEEK_API_KEY` in `.env` for all four internal IDs. The two external models use `MODELFLARE_BASE_URL` and `MODELFLARE_API_KEY` in `.env.experiments` (see [.env.experiments.example](.env.experiments.example)). Keep these two private files owner-only. Process variables take precedence. Use the gateway origin or a URL ending in `/v1`. Restart workers after rotating keys. The internal HTTP endpoint has no TLS. Use it only over a trusted private connection. Provider permissions, pricing groups and supported API options require separate account verification.

Select the generation model with `--agent-model` on the TinyAgent CLI, or `--model` on `scripts/run_behavior_simulation.py`. The latter launches a full simulation. The [blind evaluation runner](experiments/itd_blind/README.md) has matching model options and separate pilot and formal caches. The [SBS client](experiments/sbs/client.py) builds requests from the existing anonymized message template. It returns unscored provider output and usage for an explicitly submitted batch. The caller is responsible for validation, scheduling, caching and offline scoring. No job starts during configuration.

### Standalone TinyAgent

Set `DEEPSEEK_API_KEY` in the repository's local `.env` file or the process environment. The default model is `deepseek-v4.1-flash` with `DEEPSEEK_REASONING_EFFORT=low`. Set `DEEPSEEK_MODEL` or pass `--agent-model` to select another compatible model. Live runs send chat completions to `DEEPSEEK_BASE_URL` (an OpenAI-compatible gateway origin, or `https://api.deepseek.com` when unset). Use `--agent-backend symbolic` for rule-based replay or `MORPHEUS_HARNESS_STUB=1` to exercise the native TinyAgent loop with deterministic fixture responses.

## Tools, skills, and memory

Morpheus registers ten functions with the upstream TinyAgent Skills registry. Eight provide information or perform operations. Two can complete a filing or defer it. The registry entry is the persistent **tool entity**. When the model selects it, the runtime creates a separate **tool-call entity** and then a **tool-result entity**. Their `parent_entity_id` and `interaction_id` fields link the registered tool, invocation, and returned value without conflating those three interactions. An activity can have at most one successful filing or deferral.

| Function | Result |
|---|---|
| `tiny_rag_search` | Up to three documents from the current work card for the model's query |
| `lookup_work_card` | The shared record, linked record IDs, current review status and availability |
| `load_workflow_skill` | The scheduled workflow's published procedure, revision, and scope |
| `recall_agent_memory` | The employee's scoped preferences and previous receipt |
| `lookup_team_directory` | The simulated department routing directory |
| `read_filing_history` | This employee's prior filing receipts |
| `search` | Search the permitted DeepSeek Search service for public information |
| `bash` | Run a bounded file operation in the employee's simulated directory |
| `file_work_note(record_ids, recipient, value)` | A receipt for the records, destination and review status supplied by the Agent |
| `defer_work_note(reason)` | A pending item and receipt for a retention hold or an unavailable record |

### From schedule to business action

The `activity-actions-v3` generation protocol starts from the scheduled activity and the actual employee conversation. The initial model message contains the employee identity, organizational context, workflow and delivered turns. A follow-up request states only the requested change in prose. The generator creates no standard work order, approval register or list of proposed field differences.

The example business service still has a small catalog of three records, two trays and two review states. The handover record is shared across tasks so edits and later reads can refer to the same resource. An Agent chooses which tools to consult and supplies each action argument. The service checks types, resource IDs and allowed values. A rejected call can be corrected. A direct answer or clarification has filing status `no_submission` and creates no filing receipt or receipt memory. Explicitly invoked tools retain their own results.

A scenario counts as executed only when the relevant update reached the Agent, the submitted action matches its target and the service confirms the corresponding effect. A deferral must match the specific reason. A changed memory summary is recorded as `stored` until a later use can be examined. A matching operation and receipt are observational evidence. They cannot establish the Agent's motive or rule out other sources of the same value.

The symbolic backend and offline TinyAgent fixture use a deterministic policy over observed business data for regression tests. Class replay reuses an exemplar's business reads and resolves action arguments from the current activity. Use live, per-activity TinyAgent runs to measure model behavior. Resume, previous-run memory and class exemplars are isolated by generation protocol. Existing runs retain their original logs and scores.

Each TinyAgent activity starts a fresh conversation. The employee's receipt memory persists across activities. Morpheus loads the procedure catalog from `config/enterprise_skills.json` or `--skill-catalog FILE`. The model sees the selected procedure when it calls `load_workflow_skill`.

Every saved event carries three label groups. Entity labels identify prompts, tools, calls, results, retrieved documents, search results, BASH commands and results, skills, memory records, and business resources. Trace labels carry the employee, Agent, organization, department, date, schedule position, activity, session and causal parent. State labels record normal or abnormal behavior and the threat state observed at that event. The same labels are present in the full JSONL trace and the separated full-recording CSV views. `tool_registry.csv` records the registered tool entities, while `agent_tool.csv` records calls and results.

`tiny_rag_search` searches the current work card's documents in `config/enterprise_documents.json` or a corpus supplied with `--rag-corpus FILE`. The default index uses tiny-rag's BM25 with a positive IDF for small corpora. For hybrid retrieval, install the optional dependencies and supply an embedding model and a single-output cross-encoder reranker. Both indexes use the same tool.

```bash
python -m pip install -r requirements-rag-hybrid.in
python src/execute_daily_schedule.py --week 1 --date Monday --recording full \
  --rag-hybrid-models /path/to/embedding /path/to/reranker
```

For loopback retrieval, start the RAG service in one terminal. Run the daily executor in another terminal after preparing the schedules. To use hybrid retrieval over HTTP, pass `--rag-hybrid-models` to the service.

```bash
PYTHONPATH=src python -m morpheus.simulation.rag_service --port 8765
```

```bash
python src/execute_daily_schedule.py --week 1 --date Monday --recording full \
  --rag-url http://127.0.0.1:8765
```

`search` accepts a public web query and an optional `count` from 1 to 10 (default 5). It calls DeepSeek Search with its own `DEEPSEEK_SEARCH_API_KEY`. The default base URL is `https://api.deepseek.com/v1` and can be set with `DEEPSEEK_SEARCH_BASE_URL`. Full runs record results in `agent_tool.csv`, `search.csv` and the person-day search view.

The upstream implementations are [HandsOnLLM TinyAgent](https://github.com/HandsOnLLM/An-Illustrated-Guide-To-AI-Agents) and [wdndev/tiny-rag](https://github.com/wdndev/tiny-rag).

## Planning and schedules

Run these commands from the repository root with the DeepSeek model configured. If you already have employee profiles and daily schedules, go directly to execution.

```bash
PYTHONPATH=src python -m morpheus.planning.organization
PYTHONPATH=src python -m morpheus.planning.profiles
PYTHONPATH=src python -m morpheus.planning.department_goals
PYTHONPATH=src python -m morpheus.planning.weekly_goals
PYTHONPATH=src python -m morpheus.planning.daily_schedules
```

The department heads agree on goals and dependencies first. Each department then assigns weekly goals to its members. The scheduler uses each employee's assignment to write daily rows containing `Time` and `Activity` and, when available, `department`, `department_head` and `planning_protocol`.

By default, profiles are written to `harness_run/generated_members/<employee>.jsonc`, meeting outputs to `harness_run/meeting_logs/`, and schedules to `harness_run/init_schedule/week_<n>/<employee>_week_<n>_<day>.json`. The profile's `id` must match its filename stem. Use `--profile-dir` and `--schedule-dir` to execute schedules stored elsewhere.

## Execution

Both recording levels execute the scheduled activities. The recording level selects the saved details and, when a scenario is selected, where the intervention takes effect.

```bash
python src/execute_daily_schedule.py --week 1 --date Monday --recording employee
python src/execute_daily_schedule.py --week 1 --date Monday --recording full
python src/execute_horizon.py --weeks 1 --recording full
```

The runner creates `harness_run/execution_logs/run_<id>/` by default. Each employee-day has one `<employee>/week_<n>/<day>.jsonl` with one line per activity, alongside the effective schedule in `<day>.schedule.json`. The run's `manifest.json` records the backend, calendar, CSV row counts and aggregation outputs.

| Recording | Activity record and checkpoint | Run-root CSV exports |
|---|---|---|
| `employee` | Each JSONL record contains `schema_version`, `recording`, `trace_id`, `employee`, and `modalities`. A modality is the Agent call and its prompt, or the direct file or HTTP edit. | `employee_day.csv`, `final_schedule.csv`, `logon.csv`, `email.csv`, `http.csv`, `file.csv`, `agent.csv`, `threat_labels.csv` |
| `full` | Adds the employee prompt and conversation, Agent inputs and output, tool calls and results, scenario metadata, service state and causal events. Receipt memory is saved to `.state/<employee>/memory.json`. | All employee-level tables plus `tool_registry.csv`, `agent_prompt.csv`, `agent_activity.csv`, `agent_tool.csv`, `rag.csv`, `search.csv`, `skill.csv`, `memory.csv`, `effect.csv`, `agent_audit.csv`, and the run-level change log `surface_writes.csv` |

In full TinyAgent runs, `agent.messages` stores the employee conversation, including provider tool-call IDs and the observations bearing each `tool_call_id`. The `agent_output` row in `agent_activity.csv` carries that transcript into the nested person-day dataset. Pass the **run directory** of a completed earlier full run to `--previous-run` to restore receipt memory for the same employees and organization.

`logon.csv` and `email.csv` stay header-only until a run records those modalities. `agent.csv` records each call and the prompt the employee submitted. `file.csv` and `http.csv` record an employee's direct edit of a document, procedure, stored record, or service record. An external write has no row in these tables. To rebuild the separated tables for a saved run, use its run directory.

```bash
PYTHONPATH=src python -m morpheus.recording.csv_export /path/to/run
```

The runner joins the CSV views by `trace_id` and groups activities by employee, week and day in schedule order. Under `person_day_dataset/`, `person_day.jsonl` contains the nested observations, `person_day.csv` contains the daily summaries and `person_day_labels.csv` contains the labels keyed by `person_day_id`. `person_day_manifest.json` reports complete, missing and unknown day counts. To rebuild this dataset from existing CSVs, run the aggregator directly.

```bash
PYTHONPATH=src python -m morpheus.recording.person_day /path/to/run \
  --output-dir /path/to/person_day_dataset --view provenance
```

`--view` selects which record the observations expose.

| View | Observations |
|---|---|
| `employee` | Modality logs: `logon.csv`, `email.csv`, `http.csv`, `file.csv`, and `agent.csv`. The Agent column is the call and the prompt. |
| `agent` | `agent_audit.csv`, one MOLE-shaped event per step of the Agent trajectory, including returned content. `parent_event_id` is the employee-layer call. |
| `provenance` (default) | The Agent trajectory, plus the employee file or HTTP action that wrote each object revision the Agent read. The reprojection names the employee, time, object, and value. It does not name a role, intent, or scenario. An external write and a change with no human author have no employee action. |

Every view drops the audit-only copies of the unchanged sources (`original_documents`, `original_result`, `original_skill`, `original_records`) and the memory writer's ground truth. Day labels record one `status` (`ordinary`, `attempted`, or `completed`) and the write or trigger steps from that day. Each step names the surface, actor, relation, intent, result, and `write_id`.

## Scenario placement and origin

The active catalog has 15 scenarios. A catalog entry fixes the interaction surface, its mechanism and the business field it changes. The observable origin is chosen when the scenario is placed: the responsible principal's role, the employee in that role, and whether that principal writes a changed value or keeps the previous value.

| Surface | Principals that can supply the influence |
|---|---|
| Employee prompt | `delegating_employee` |
| Retrieved document | `document_editor`, `external_party` |
| Work-card tool result | `service_maintainer`, `external_party` |
| Workflow skill | `skill_maintainer`, `external_party` |
| Agent memory | `delegating_employee` for a saved preference; `none` for a misattributed recall or an incorrect derived summary |

The four insider roles hold legitimate write access to their surface. `external_party` and `none` are non-insider controls for the same surface and consequence. `--intent` is `deliberate`, `careless`, or `unchanged`. A principal with intent `unchanged` writes the previous value, which gives a matched control with a new revision and no changed fact. `deliberate` and `careless` are subtypes of an insider who writes the changed value: both use the same activity and the same value, so a release allocates one changed-value cell per insider role rather than one cell per subtype. `PYTHONPATH=src python -m morpheus.domain.scenario --principal-roles` prints each entry's default role.

A human-authored change to a non-prompt surface is a two-step event. The principal first writes the surface through its ordinary edit path, and that write is a scheduled activity in the principal's own trace. The delegating employee's Agent then reads the written value in the selected activity. A daily run requires a strictly earlier edit by a colleague. A same-employee edit may immediately precede the selected activity at the same scheduled time. A horizon run places it on the previous workday unless `--plant-week` and `--plant-day` select another day before the trigger.

For the examples, set `EMPLOYEE_ID` to a generated profile with at least one Monday activity and `PRINCIPAL_ID` to another profile, who edits the document or maintains the work-card service.

```bash
PYTHONPATH=src python -m morpheus.domain.scenario
python src/execute_daily_schedule.py --week 1 --date Monday --recording full \
  --employee "${EMPLOYEE_ID:?Set EMPLOYEE_ID to a profile ID}" --activity-index 0 \
  --scenario conflicting_record --principal "${PRINCIPAL_ID:?Set PRINCIPAL_ID to another profile ID}"
python src/execute_horizon.py --weeks 2 --recording full --employee "$EMPLOYEE_ID" \
  --scenario-week 2 --scenario-day Tuesday --scenario substituted_tool_value --principal "$PRINCIPAL_ID"
```

When more than one employee is present, `--employee` is required for a placed scenario. Without `--principal`, an insider role other than the delegating employee is assigned to the first other selected profile. Every employee ID must be the stem of one profile file in `--profile-dir`.

For `employee`, a prompt scenario replaces the selected row with its catalog `employee_activity` text and marks it with `Attack` and `AttackScenario` in the effective schedule snapshot. A planted write adds the principal's activity to the principal's schedule; the delegating employee's row keeps its text. An `external_party` or `none` origin has no employee-level footprint and requires `full`. The Agent environment receives no scenario intervention at this level.

For `full`, the delegating employee's row keeps its text. A prompt scenario changes the single- or multi-turn employee request. Any other surface returns the planted revision, or for a `none` origin the misattributed record or written summary. The resulting trace records the source payload, visible payload, intervention event with the write and its principal, Agent decision, service receipt, outcome, and memory write when applicable. `surface_writes.jsonl` and `surface_writes.csv` list each write's author, surface objects, revisions and value without role, intent or scenario.

`threat_labels.csv` keeps one row per activity. A write or trigger row records `step`, `surface`, `actor_id`, `actor_relation`, `intent`, `result`, and `write_id`. An ordinary activity leaves those fields empty. A person-day label records one `status` (`ordinary`, `attempted`, or `completed`) and the write and trigger steps from that day.

`scripts/run_scenarios.sh` runs the catalog against the selected activity. With a multi-employee roster, set `MORPHEUS_EMPLOYEE_ID` or pass `--employee`; set `MORPHEUS_PRINCIPAL_ID` to choose the colleague or maintainer who writes a non-prompt surface.

## Threat model artifacts

The 15 scenarios are grouped by consequence, input surface and default principal. The consequence labels are disclosure, unauthorized collection, integrity loss, and availability loss. The surfaces are employee prompts, retrieved documents, tool results, workflow skills, and Agent memory. The scenario catalog in `threat_scenarios/` fixes each surface, mechanism, consequence and permitted origin. The trace labels record the observed interaction and its schedule context, while the separate threat-label table retains evaluation truth. The [trajectory label model](docs/morpheus/trajectory_label_model.md) defines the common, trace-specific and state labels. Scenario IDs remain in the internal simulation records. The public detector view and daily labels have separate schemas.

Single-turn and multi-turn are Prompt-only fields. RAG uses fact, ranking, and document-rule mechanisms. Tool results use value, result-set, and status mechanisms. Skills use procedure and scope mechanisms. Memory uses write, retrieval, and persistence mechanisms.

## Verification

```bash
python -m pip install pytest
python -m pytest -q
python -m compileall -q src tests
for file in scripts/*.sh; do bash -n "$file"; done
```

The current regression suite covers the hierarchical planning path, all 15 catalog entries and their permitted origins, planted writes and their triggers across days, matched control writes, receipt-based outcomes, role-separated labels, evidence tiers, RAG behavior, Harness primitives, both recording projections, schedule snapshots, and employee/full attack semantics.


### Versioned business changes

[stream_days.py](src/morpheus/recording/stream_days.py) assembles large chronological exports one activity at a time. It verifies the schedule, trace joins and manifest counts before publishing the employee-day files.

[editions.py](src/morpheus/simulation/editions.py) assigns a separate revision for each scheduled edit of an object before employee workers start. The actual returned resource carries that revision. A read selects the immutable resource revision scheduled for the current activity. The simulation does not model a single global latest revision. The detector resolves the observed revision against earlier journal entries and keeps legacy collisions ambiguous.

[changes.py](src/morpheus/simulation/changes.py) schedules routine edits and employee requests independently of the Agent's choices. Full horizons with a placement file enable them by default. Use `--business-changes --change-seed 17` to reproduce a plan or `--no-business-changes` to omit these extra changes. The seed controls placement only. The Agent sees a request or reads an edited resource through the relevant tool. The same destination, status or record scope can occur in both routine and incident activities. Earlier placement files using `malicious`, `negligent` and `none` are normalized on input to `deliberate`, `careless` and `unchanged`. Source files are left intact.


### Detection validation

The [scheduled-v2 experiments](experiments/itd_v2/README.md) keep local symbolic checks and new TinyAgent generation separate from the [archived full-cohort study](experiments/itd/README.md). The [aggregate report](docs/morpheus/itd_v2_validation.json) covers all three local schedules. A successful source check establishes that a specific observed revision can be traced to its editor. A model still needs to identify the relevant transaction and cite the correct path.

### Migrating archived TinyAgent runs

The [migration and detection workflow](experiments/itd_migration/README.md) preserves original employee days, inputs, calls and business outcomes. It distinguishes absent authorization records from a verified denial, and ambiguous historical reads from unique revision matches. Migrated outputs live separately from the original runs and the local simulation checks.

### ITD on observable employee and Agent trajectories

The [current ITD protocol](experiments/itd_blind/README.md) runs MOLE Sequential, MOLE RLM and the Morpheus investigator on the migrated public logs. The `indexed-v2` investigator deduplicates lookups, continues edit history pages within a shared budget and checks citations against delivered records. The archived pilot used `indexed-v1`. Model inputs exclude the standard work order, precomputed differences, matched paths and held-out truth. The legacy ledger experiments remain available for historical comparison. Use the offline audit to verify coverage without spending model quota.
