# Morpheus-Harness

Morpheus simulates work in internet, finance and AI companies. Planning starts with project membership, permissions and business materials. Department heads coordinate goals and dependencies, teams allocate weekly objectives and employees delegate scheduled activities through [TinyAgent](https://github.com/HandsOnLLM/An-Illustrated-Guide-To-AI-Agents). The daily and horizon executors run **enterprise-v1**. The [protocol and scenario table](docs/enterprise.md) describes when a change is visible, when it affects a service and when the resulting business state violates company policy.

## Run an offline example

From the repository root, after installation, point the runner at an existing organization. The example uses the sibling experiment workspace. Each invocation creates a separate run directory.

```bash
export PYTHONPATH=src:.
org=../experiment_schedules/internet
.venv/bin/python src/execute_horizon.py --industry internet --weeks 1 --employees 24 \
  --profile-dir "$org/generated_members" --schedule-dir "$org/init_schedule" \
  --recording full --cases 36 --agent-backend symbolic --output-dir ../output/morpheus/demo
```

The offline actor issues native tool calls through TinyAgent. It exercises the software contract and is excluded from model scoring. Omitting `--agent-backend symbolic` selects live model inference unless the explicit stub environment variable is set. The simulated business services never send email, manipulate host files or contact real enterprise systems.

## Execution

| Entry | Purpose |
|---|---|
| [Daily](src/execute_daily_schedule.py) | Use `--week 1 --date Monday` for a single day. |
| [Horizon](src/execute_horizon.py) | Use `--start-week 1 --weeks 10` for continuous shared project state. |
| [Experiment generation](scripts/run_behavior_simulation.py) | Launch a live ten-week scenario with 1,000 planned intervention days. |
| [Coordinated planning](scripts/generate_experiment_schedules.py) | Generate project-aware weekly and daily objectives, then validate a complete calendar. This uses the configured model. |
| [Batch generator](scripts/generate_calendar_batch.py) and [progress page](scripts/calendar_progress.py) | Run three reviewed calendars with up to six live TinyAgent activities per company, ordered commits and restartable checkpoints. See the [batch guide](docs/coordinated_batch.md). |
| [Offline integration](scripts/check_enterprise.py) | Use `--review-only` to export three verified calendars without model requests. By default, the check runs two weeks with each full roster. A missing service operation triggers a separate ten-week coverage check. |

The company manifest supplies the industry unless specified. Use `--recording employee` for employee activities alone. Selected activities are changed in memory and the source schedules remain unchanged. In `full`, employees retain their scheduled activities. The [15-case catalog](config/enterprise_cases.json) changes a request or a versioned object through the same editing interface as routine work. Omit `--cases` for an ordinary run. An explicit enterprise placement file is also supported. Planned counts cannot be interpreted as realized attack counts.

Python callers can use `morpheus.cli.runner.build_enterprise_parser` with `run_schedules`. For a live restart, pass `--resume-run /path/to/previous-run` with the same settings. Complete, identical model activities replay locally into a new run.

In coordinated runs, the calendar defines the business records for both ordinary edits and experimental placements. Each record has its own revision history. A missing or replaced record cannot silently redirect a planned edit. New runs use `project-3.6` and require a fresh calendar review and a separate checkpoint directory from earlier runs.

Reviews and drafts belong in the response. For email handoffs the agenda asks for findings in the message body and the current file as an attachment. The agenda asks the agent to share the existing copy and to edit the source only when separately requested. Agents retain their normal tools and permissions. Each append accepts up to 4,096 new characters against the version read. Agents see the latest page of long documents and can use `read_document_page` for earlier content. Service records and delivered attachments retain the full text.

The shared company clock orders events by workday, time, employee and schedule position. Reads see the latest published revision at that point. A later replacement can displace an earlier edit. The run keeps project membership, permissions, service state, delivered messages and per-user receipt memory across days. Use one horizon for a longitudinal experiment.

## Tools and observations

| Group | Registered functions |
|---|---|
| Workspace and context | `list_resources`, `read_resource`, `lookup_directory`, `read_inbox`, `search`, `bash` |
| Documents, skills and memory | `tiny_rag_search`, `load_workflow_skill`, `recall_agent_memory` |
| Files and mail | `read_file`, `read_document_page`, `edit_file`, `share_file`, `delete_file`, `send_mail` |
| Data and access | `query_table`, `export_table`, `grant_access`, `revoke_access` |
| Project work | `assign_task`, `set_task_status`, `update_config`, `publish_article` |

The model sees a unified `read_resource` schema. The registry also accepts `read_file` and `query_table` for compatibility. The registry uses [tiny-rag](https://github.com/wdndev/tiny-rag) BM25 retrieval. Search reads the simulated asset catalog. Bash accepts only `pwd`, `ls` and `cat RESOURCE` in a virtual workspace. A definition, a contact binding, a tool invocation and its returned result have separate identities.

Each employee request and its follow-ups share one tool budget. A direct read shows the current owner, classification, protection and applicable edit authority. Assignment transfers task ownership. An editor grant leaves ownership unchanged. The model decides which supported steps to take and reports missing evidence separately. If two batches make no progress and budget remains, the model gets one opportunity per activity to review pending work. A change or delivery requires a matching service receipt and a verified effect.

The run directory contains `manifest.json`, public event JSONL, separated CSVs and a chronological daily JSONL. Full runs write private intervention, effect and daily reference records in a separate directory. The [blind monitors](experiments/itd_blind/enterprise.py) read the public day file. Only Morpheus may look up earlier employee publications. The [offline scorer](experiments/itd_blind/enterprise_score.py) replays frozen predictions before opening the daily labels.

## Source map

- `src` · [execute_daily_schedule.py](src/execute_daily_schedule.py), [execute_horizon.py](src/execute_horizon.py)
- `src/morpheus` · [__init__.py](src/morpheus/__init__.py)
- `src/morpheus/cli` · [__init__.py](src/morpheus/cli/__init__.py), [context.py](src/morpheus/cli/context.py), [runner.py](src/morpheus/cli/runner.py)
- `src/morpheus/domain` · [__init__.py](src/morpheus/domain/__init__.py), [calendar.py](src/morpheus/domain/calendar.py), [jsonutil.py](src/morpheus/domain/jsonutil.py), [schedule.py](src/morpheus/domain/schedule.py)
- `src/morpheus/enterprise` · [__init__.py](src/morpheus/enterprise/__init__.py), [audit.py](src/morpheus/enterprise/audit.py), [batch.py](src/morpheus/enterprise/batch.py), [checkpoint.py](src/morpheus/enterprise/checkpoint.py), [documents.py](src/morpheus/enterprise/documents.py), [planning.py](src/morpheus/enterprise/planning.py), [run.py](src/morpheus/enterprise/run.py), [services.py](src/morpheus/enterprise/services.py), [tiny_rag.py](src/morpheus/enterprise/tiny_rag.py), [tools.py](src/morpheus/enterprise/tools.py), [workspace.py](src/morpheus/enterprise/workspace.py)
- `src/morpheus/model` · [__init__.py](src/morpheus/model/__init__.py), [experiment.py](src/morpheus/model/experiment.py), [planning.py](src/morpheus/model/planning.py), [tinyagent.py](src/morpheus/model/tinyagent.py)
- `src/morpheus/planning` · [__init__.py](src/morpheus/planning/__init__.py), [agenda.py](src/morpheus/planning/agenda.py), [daily_schedules.py](src/morpheus/planning/daily_schedules.py), [department_goals.py](src/morpheus/planning/department_goals.py), [departments.py](src/morpheus/planning/departments.py), [hierarchy.py](src/morpheus/planning/hierarchy.py), [inputs.py](src/morpheus/planning/inputs.py), [meetings.py](src/morpheus/planning/meetings.py), [organization.py](src/morpheus/planning/organization.py), [profiles.py](src/morpheus/planning/profiles.py), [weekly_goals.py](src/morpheus/planning/weekly_goals.py), [workplace.py](src/morpheus/planning/workplace.py)
- `src/morpheus/recording` · [__init__.py](src/morpheus/recording/__init__.py), [schema.py](src/morpheus/recording/schema.py)
- `src/tinyrag` · [__init__.py](src/tinyrag/__init__.py)
- `src/tinyrag/searcher` · [__init__.py](src/tinyrag/searcher/__init__.py)

## Verification

```bash
export PYTHONPATH=src:.
.venv/bin/python -m pytest -q
.venv/bin/python scripts/check_enterprise.py --out ../output/morpheus/enterprise-check-01
```

Add `--full-calendar` to exercise all 15,000 employee-days with outbound connections blocked. The integration command expects the three original schedule trees and a sibling MOLE checkout. Use `--schedules DIR` to check a different set of calendars and a fresh output directory for every check. See the [calendar audit](docs/enterprise_calendar_09.md) for the scope of the offline results. A single run can also be checked with `python -m experiments.itd_blind.enterprise_campaign RUN`. See the [detection guide](experiments/itd_blind/README.md) for metered live capture, replay and scoring.

The [Phase 2 paired normal-work check](docs/enterprise_phase2_16.md) compares 240 live activities under project-3.4 and project-3.6. It covers document updates, delivered handoffs, unintended changes and offline replay. No interventions were scheduled.

## Historical releases

The [previous archive](docs/operations_replay_2026-12-18.md) and [Phase 1B results](docs/phase_1b_smoke_2026-12-18.md) describe the retired filing protocol. Its source, configuration, migration utilities and tests remain available in [revision eb28988](https://github.com/UCAS-zhaijinyang/Morpheus/tree/eb28988). Run historical analyses in a separate checkout. The current CLI executes only enterprise-v1.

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

## Planning and schedules

### Preview an existing calendar offline

The three archived experiment trees work directly. The planner keeps employee IDs, time slots and weekly goals, adapts legacy activity text to the available project materials and matches asynchronous exchanges across calendars. This is a deterministic adaptation. It leaves the source files intact. Preview a calendar before running any agents.

```bash
export PYTHONPATH=src:.
org=../experiment_schedules/internet
.venv/bin/python src/execute_horizon.py --weeks 10 --schedule-mode coordinated \
  --profile-dir "$org/generated_members" --schedule-dir "$org/init_schedule" \
  --plan-only --output-dir ../output/morpheus/calendars
```

The returned `output` directory contains the initial `agenda.jsonl`, a company-wide synthetic inventory in `resources.json` and their hashes in `manifest.json`. Keep the inventory for auditing. Agents see their permitted resources and detectors see the public event stream. Reuse the same roster, dates, seed and resource file with `--check-plan DIRECTORY` in place of `--plan-only` to reject a changed calendar or inventory before execution. The preview omits interventions and creates no business events.

The default `--schedule-mode auto` coordinates versioned enterprise schedules and the archived scenarios with a manifest and hierarchy. Other calendars retain their original text. Use `--schedule-mode coordinated` for a custom organization with a known industry and departments. Use `--schedule-mode original` to execute the supplied activities verbatim. Automatic resume follows the previous run's mode.

Each exchange uses one sender and one reviewer, separated by at least 40 minutes on the same day or scheduled on consecutive workdays. Each employee can send and receive one planned exchange per day. If no eligible slot exists, the employee prepares review questions independently. Cross-project exchanges confer no access. A matching service receipt can update the reviewer's request. A missing receipt leaves the dependency open. A subsequent workday can also surface an unfinished task, a changed revision or a newly issued working copy. The agent chooses its actions.

### Generate new experiment schedules

With the model configured, run `.venv/bin/python scripts/generate_experiment_schedules.py internet` or omit the company for all three. The generator uses [department workstreams](config/department_workstreams.json) to initialize the enterprise before the council meets. The default destination is `../experiment_schedules_coordinated`. Set `MORPHEUS_EXPERIMENT_DIR` to choose another root. The generator refuses to overwrite unversioned schedules.

New drafts specify `Time`, `Activity`, one to three visible `Resources` and an optional `Contact`. The planner validates these fields, orders the proposals and applies the company time distribution. Drafts retain the assignment and planning digests. The experiment launcher verifies the published calendar before running. It will stop if a new schedule tree is incomplete. Where no new tree exists it uses the archived schedules with automatic coordination. For small runs, `--active-users` keeps the full roster. `--employees` also keeps the roster for versioned drafts, whose asset IDs depend on it, and restricts the roster for historical schedules.

To run each planning stage separately, configure the company and directories first. A standalone organization without a scenario manifest can still use the original two-field daily format.

```bash
PYTHONPATH=src python -m morpheus.planning.organization
PYTHONPATH=src python -m morpheus.planning.profiles
PYTHONPATH=src python -m morpheus.planning.department_goals
PYTHONPATH=src python -m morpheus.planning.weekly_goals
PYTHONPATH=src python -m morpheus.planning.daily_schedules
```

The department heads agree on goals and dependencies first. Each department then assigns weekly goals to its members. The scheduler attaches `department`, `department_head` and `planning_protocol` when available.

By default, profiles are written to `harness_run/generated_members/<employee>.jsonc`, meeting outputs to `harness_run/meeting_logs/`, and schedules to `harness_run/init_schedule/week_<n>/<employee>_week_<n>_<day>.json`. The profile's `id` must match its filename stem. Use `--profile-dir` and `--schedule-dir` to execute schedules stored elsewhere.
