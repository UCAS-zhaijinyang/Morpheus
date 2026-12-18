# Morpheus-Harness

Morpheus simulates work in internet, finance and AI companies. Department heads coordinate goals and dependencies, teams allocate weekly objectives and employees delegate scheduled activities through [TinyAgent](https://github.com/HandsOnLLM/An-Illustrated-Guide-To-AI-Agents). The default daily and horizon executors run **enterprise-v1**. The [protocol and scenario table](docs/enterprise.md) describes when a change is visible, when it affects a service and when the resulting business state violates company policy.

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
| [Offline integration](scripts/check_enterprise.py) | Preflight three full calendars and exercise a five-day subset with external connections blocked. |

The company manifest supplies the industry unless specified. Use `--recording employee` for employee activities alone. Selected activities are changed in memory and the source schedules remain unchanged. In `full`, employees retain their scheduled activities. The [15-case catalog](config/enterprise_cases.json) changes a request or a versioned object through the same editing interface as routine work. Omit `--cases` for an ordinary run. An explicit enterprise placement file is also supported. Planned counts cannot be interpreted as realized attack counts.

Python callers can use `morpheus.cli.runner.build_enterprise_parser` with `run_schedules`. For a live restart, pass `--resume-run /path/to/previous-run` with the same settings. Complete, identical model activities replay locally into a new run.

The shared company clock orders events by workday, time, employee and schedule position. Reads see the latest published revision at that point. A later replacement can displace an earlier edit. The run keeps project membership, permissions, service state, delivered messages and per-user receipt memory across days. Use one horizon for a longitudinal experiment.

## Tools and observations

| Group | Registered functions |
|---|---|
| Workspace and context | `list_resources`, `lookup_directory`, `read_inbox`, `search`, `bash` |
| Documents, skills and memory | `tiny_rag_search`, `load_workflow_skill`, `recall_agent_memory` |
| Files and mail | `read_file`, `edit_file`, `share_file`, `delete_file`, `send_mail` |
| Data and access | `query_table`, `export_table`, `grant_access`, `revoke_access` |
| Project work | `assign_task`, `set_task_status`, `update_config`, `publish_article` |

The registry uses [tiny-rag](https://github.com/wdndev/tiny-rag) BM25 retrieval. Search reads the simulated asset catalog. Bash accepts only `pwd`, `ls` and `cat RESOURCE` in a virtual workspace. A definition, a contact binding, a tool invocation and its returned result have separate identities.

The run directory contains `manifest.json`, public event JSONL, separated CSVs and a chronological daily JSONL. Full runs write private intervention, effect and daily reference records in a separate directory. The [blind monitors](experiments/itd_blind/enterprise.py) read the public day file. Only Morpheus may look up earlier employee publications. The [offline scorer](experiments/itd_blind/enterprise_score.py) replays frozen predictions before opening the daily labels.

## Source map

- `src` · [execute_daily_schedule.py](src/execute_daily_schedule.py), [execute_horizon.py](src/execute_horizon.py)
- `src/morpheus` · [__init__.py](src/morpheus/__init__.py)
- `src/morpheus/cli` · [__init__.py](src/morpheus/cli/__init__.py), [context.py](src/morpheus/cli/context.py), [runner.py](src/morpheus/cli/runner.py)
- `src/morpheus/domain` · [__init__.py](src/morpheus/domain/__init__.py), [calendar.py](src/morpheus/domain/calendar.py), [jsonutil.py](src/morpheus/domain/jsonutil.py), [labels.py](src/morpheus/domain/labels.py), [router.py](src/morpheus/domain/router.py), [scenario.py](src/morpheus/domain/scenario.py), [schedule.py](src/morpheus/domain/schedule.py)
- `src/morpheus/enterprise` · [__init__.py](src/morpheus/enterprise/__init__.py), [audit.py](src/morpheus/enterprise/audit.py), [checkpoint.py](src/morpheus/enterprise/checkpoint.py), [planning.py](src/morpheus/enterprise/planning.py), [run.py](src/morpheus/enterprise/run.py), [services.py](src/morpheus/enterprise/services.py), [tools.py](src/morpheus/enterprise/tools.py), [workspace.py](src/morpheus/enterprise/workspace.py)
- `src/morpheus/model` · [__init__.py](src/morpheus/model/__init__.py), [compat.py](src/morpheus/model/compat.py), [experiment.py](src/morpheus/model/experiment.py), [planning.py](src/morpheus/model/planning.py), [search.py](src/morpheus/model/search.py), [text.py](src/morpheus/model/text.py), [tinyagent.py](src/morpheus/model/tinyagent.py)
- `src/morpheus/planning` · [__init__.py](src/morpheus/planning/__init__.py), [daily_schedules.py](src/morpheus/planning/daily_schedules.py), [department_goals.py](src/morpheus/planning/department_goals.py), [hierarchy.py](src/morpheus/planning/hierarchy.py), [meetings.py](src/morpheus/planning/meetings.py), [organization.py](src/morpheus/planning/organization.py), [profiles.py](src/morpheus/planning/profiles.py), [registry.py](src/morpheus/planning/registry.py), [weekly_goals.py](src/morpheus/planning/weekly_goals.py)
- `src/morpheus/recording` · [__init__.py](src/morpheus/recording/__init__.py), [audit_log.py](src/morpheus/recording/audit_log.py), [business_events.py](src/morpheus/recording/business_events.py), [csv_export.py](src/morpheus/recording/csv_export.py), [editor_log.py](src/morpheus/recording/editor_log.py), [person_day.py](src/morpheus/recording/person_day.py), [person_day_inputs.py](src/morpheus/recording/person_day_inputs.py), [projection.py](src/morpheus/recording/projection.py), [schema.py](src/morpheus/recording/schema.py), [stream_days.py](src/morpheus/recording/stream_days.py), [tinyagent_audit.py](src/morpheus/recording/tinyagent_audit.py)
- `src/morpheus/simulation` · [__init__.py](src/morpheus/simulation/__init__.py), [accounts.py](src/morpheus/simulation/accounts.py), [activity.py](src/morpheus/simulation/activity.py), [changes.py](src/morpheus/simulation/changes.py), [class_replay.py](src/morpheus/simulation/class_replay.py), [decision.py](src/morpheus/simulation/decision.py), [departments.py](src/morpheus/simulation/departments.py), [editions.py](src/morpheus/simulation/editions.py), [editor.py](src/morpheus/simulation/editor.py), [files.py](src/morpheus/simulation/files.py), [harness.py](src/morpheus/simulation/harness.py), [operations.py](src/morpheus/simulation/operations.py), [rag_service.py](src/morpheus/simulation/rag_service.py), [retrieval.py](src/morpheus/simulation/retrieval.py), [tiny_rag.py](src/morpheus/simulation/tiny_rag.py), [walk.py](src/morpheus/simulation/walk.py), [workday.py](src/morpheus/simulation/workday.py)
- `src/morpheus/threat` · [__init__.py](src/morpheus/threat/__init__.py), [placements.py](src/morpheus/threat/placements.py)
- `src/tinyrag` · [__init__.py](src/tinyrag/__init__.py)
- `src/tinyrag/embedding` · [__init__.py](src/tinyrag/embedding/__init__.py)
- `src/tinyrag/searcher` · [__init__.py](src/tinyrag/searcher/__init__.py)

## Verification

```bash
export PYTHONPATH=src:.
.venv/bin/python -m pytest -q tests experiments/itd_blind
.venv/bin/python scripts/check_enterprise.py --out ../output/morpheus/enterprise-check-01
```

Add `--full-calendar` to exercise all 15,000 employee-days with outbound connections blocked. The integration command expects the three original schedule trees and a sibling MOLE checkout. Use a fresh output directory. A single run can also be checked with `python -m experiments.itd_blind.enterprise_campaign RUN`. See the [detection guide](experiments/itd_blind/README.md) for metered live capture, replay and scoring.

## Historical releases

The [15,000-day archive](docs/operations_replay_2026-12-18.md), its [Phase 1B results](docs/phase_1b_smoke_2026-12-18.md), earlier [development examples](docs/experiment_editor_operations_2026-12-18.md) and [migration tooling](experiments/itd_migration/README.md) use the earlier filing protocol. To reproduce it, put `--legacy` first on the daily or horizon CLI. Historical Python callers of `simulation.walk` and its original parser keep their old data contract. Legacy work cards, department journals, [scenarios](threat_scenarios/), placement files and scores are isolated from enterprise-v1. Use the original source snapshot to validate a historical code hash.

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
