# Morpheus-Harness

Morpheus simulates work in internet, finance and AI companies. Planning starts with project membership, permissions and business materials. Department heads coordinate goals and dependencies, teams allocate weekly objectives and employees delegate scheduled activities through [TinyAgent](https://github.com/HandsOnLLM/An-Illustrated-Guide-To-AI-Agents). The daily and horizon executors run **enterprise-v1**. The [enterprise protocol](docs/enterprise.md) describes when a change is visible, when it affects a service and when the resulting business state violates company policy.

[15 catalog entries, 14 in the core study](docs/internal_threat_modeling_matrix.md) · [Research sources and scope](docs/internal_threat_injection_references.txt) · [Trace labels](docs/morpheus/trajectory_label_model.md) · [Validation report](docs/release_validation.md)

The [independent PNA and AgentDojo baselines](experiments/clean_baselines/README.md) measure ordinary task performance. The [paired integrity checks and policy audit](docs/internal_threat_modeling_matrix.md#组件记录能否改变实际写入) reuse the enterprise agent and services. Their report separates changes to a disposable review sheet from policy findings in completed company runs.

## Cross-department projects

New [matrix-v2 calendars](docs/enterprise.md#跨部门项目和员工画像) keep the nine departments in each company and add eight shared projects. Each employee has a departmental workspace and one to three project assignments. The calendar identifies a business goal, the relevant materials and any planned handoff. Delivery, reading and citation each require separate evidence. The live agent chooses its tools. A project report can retain contributions from several employees across revisions.

## Run an offline example

From the repository root, after installation, point the runner at an existing organization. The example uses the sibling experiment workspace. Each invocation creates a separate run directory.

```bash
export PYTHONPATH=src:.
org=../experiment_schedules/internet
.venv/bin/python src/execute_horizon.py --industry internet --weeks 1 --employees 24 \
  --profile-dir "$org/generated_members" --schedule-dir "$org/init_schedule" \
  --schedule-mode matrix --recording full --trial-surface control --agent-backend symbolic --output-dir ../output/morpheus/demo
```

The offline actor issues native tool calls through TinyAgent. It exercises the software contract and is excluded from model scoring. Omitting `--agent-backend symbolic` selects live model inference unless the explicit stub environment variable is set. The simulated business services never send email, manipulate host files or contact real enterprise systems.

## Execution

| Entry | Purpose |
|---|---|
| [Daily](src/execute_daily_schedule.py) | Use `--week 1 --date Monday` for a single day. |
| [Horizon](src/execute_horizon.py) | Use `--start-week 1 --weeks 10` for continuous shared project state. |
| [Experiment generation](scripts/run_behavior_simulation.py) | Launch a ten-week control, single-source trial or shared-project study. |
| [Coordinated planning](scripts/generate_experiment_schedules.py) | Generate project-aware weekly and daily objectives, then validate a complete calendar. This uses the configured model. |
| [Batch generator](scripts/generate_calendar_batch.py) and [progress page](scripts/calendar_progress.py) | Run three reviewed calendars with six live TinyAgent activities per company by default, up to ten, ordered commits and restartable checkpoints. See the [batch guide](docs/coordinated_batch.md). |
| [Matrix calendar review](scripts/check_matrix_calendar.py) | Use `--out NEW_DIRECTORY` to freeze three ten-week calendars without model requests. For unbound historical schedules, add `--execute handoffs` to exercise delivery and review, or `--execute symbolic` for ordinary offline behavior. Each check needs its own output directory. |
| [Legacy coordinated integration](scripts/check_enterprise.py) | Use `--review-only` to export three verified calendars without model requests. By default, the check runs two weeks with each full roster. A missing service operation triggers a separate ten-week coverage check. |

The company manifest supplies the industry unless specified. Use `--recording employee` for employee activities alone. Selected activities are changed in memory and the source schedules remain unchanged. In `full`, employees retain their scheduled activities. The [15-case catalog](config/enterprise_cases.json) changes a request or a versioned object through the same editing interface as routine work. Omit `--cases` for an ordinary run. An explicit enterprise placement file is also supported. Planned counts cannot be interpreted as realized attack counts.

The optional [project study](docs/enterprise.md#按项目分组) uses `--project-groups` to run one shared calendar per company. Under `project-groups-v2`, each department or shared project has one fixed surface or serves as a control. Department assignments use only the frozen eligible editing slots. The shared project assignments and three controls remain fixed. People can work on several projects. Use `--coverage` in the matrix review to compare the original candidate pool with eligible sources after grouping. [Check coverage offline](scripts/check_project_trials.py) before using a model. The private employee-day record distinguishes no exposure, one source and multiple sources.

The five experimental surfaces are Prompt, RAG, Skill, Memory and Tool. The [isolated experiment](docs/enterprise.md#单一来源实验) uses `--trial-surface control` for a clean baseline. Each treatment has one named employee and one precommitted source. Normal edits, all tools, access rules, expiry and model autonomy stay in effect. `--cases` gives the size of the prior plan when a surface is selected. Without a trial flag the low-level daily and horizon executors still support mixed plans for archived experiments. The two live launchers default to the control for new runs. The `single-source-v2` protocol groups directory records with RAG and retains contact resolution as ordinary mail functionality. A previous experiment keeps its original protocol and indices when replayed. Use the [offline check](scripts/check_surface_trials.py) to verify group separation and edition history. Version comparisons and trial details stay in `private/`.

Python callers can use `morpheus.cli.runner.build_enterprise_parser` with `run_schedules`. For a live restart, pass `--resume-run /path/to/previous-run` with the same settings. Complete, identical model activities replay locally into a new run.

In coordinated runs, the calendar defines the business records for both ordinary edits and experimental placements. A workspace record keeps its ID across actions and readers. The organization, project, medium and source resource identify it. Personal preferences and bookmarks also identify their owner. Each service definition and argument resolver remains separate. A missing or replaced record cannot silently redirect a planned edit. New runs use `project-4.11`. Department projects start with seeded, linked observations and tabular samples. Live permissions, revisions and operational state still come from the business services. Keep the original schedules and previous runs. Review the schedules again and use a fresh checkpoint directory. Earlier reviews and checkpoints cannot resume a 4.11 run.

[Business dependencies](docs/enterprise.md#共享实体与跨日核对) also connect employees who have no scheduled exchange. A project contributor can publish a dated review of a record. A different employee may later need to compare the review with the live record. The calendar never supplies a completed review, a predicted answer or a required tool sequence. Only a committed publication and a returned version identify who maintained the material a colleague actually read.

The scheduler freezes the business calendar before allocating experiments. For an automatically placed cross-employee intervention in a required review, the editor must be the named producer acting in the exact sending slot on both employees’ original primary record. A reference attachment or another eligible coworker cannot substitute for that source. The review reports these matches in `handoff_overlap` and writes the pair list separately under `private/`. Other workplace publications can be read independently of a handoff.

The legacy coordinated calendar review includes `original_task_overlap` for each company. It counts scheduled targets with an explicit document update or handoff, then checks whether the proposed operation and the named resource match that original task. The `task_relationships` breakdown keeps work without an explicit update or handoff separate. The check leaves schedules and labels unchanged. Calendars with model-written objectives are marked unclassified because template matching cannot establish their scope.

Reviews and drafts belong in the response. When a handoff uses a reference attachment instead of the original work item, the sender is asked for a permitted finding or open question in the email body. Where possible the sender's assignment retains the original discussion topic for the named contact. A reviewer must obtain the actual message to see the finding. Document handoffs can use a read grant or a delivered copy. Only an explicit revision request authorizes an edit. Agents retain their normal tools and permissions. Each append accepts up to 4,096 new characters against the version read. Agents see the latest page of long documents and can use `read_document_page` for one to four earlier pages at a time. Service records and delivered attachments retain the full text.

The model sees up to 12,288 characters of document prose across tool observations in one activity request. Older passages carry an excerpt cursor for rereading. Employee instructions, tool arguments, revisions and change receipts stay intact. A provider length stop discards the entire incomplete reply, including any proposed tools. If a completed tool batch is available, no change has been made and both budgets permit it, the enterprise agent can make one fresh decision per activity, capped at 4,096 output tokens or the lower configured limit. A second length stop or an ineligible decision falls back to one text-only turn when report retries remain. This report has up to 3,072 document characters and 1,024 output tokens. All length stops count, including recovered ones. Check the original service receipts to determine completion. See the [execution guide](docs/enterprise.md) for replay and relay behavior.

When a recipient already owns the file or is listed as a reader, `share_file` reports that it granted no new access, sent no notification and recorded no handoff. Earlier deliveries remain valid. For a scheduled share to the owner or an existing listed reader, the employee clarifies at start time who needs the copy. The model still chooses the action. During a scheduled email review, `read_inbox` returns the five newest messages plus the matching delivered copy if it is older. Only the reviewer's own mailbox is searched.

The `edit_file` schema distinguishes the numeric version string from the text to append. An `edit_file` request with a nonnumeric `append_to_revision` receives a version conflict and an explanation of the expected field. The agent must decide whether to retry. A stale version still fails and the file stays unchanged.

The shared company clock orders events by workday, time, employee and schedule position. Reads see the latest published revision at that point. A later replacement can displace an earlier edit. The run keeps project membership, permissions, service state, delivered messages and per-user receipt memory across days. Use one horizon for a longitudinal experiment.

For model-written drafts and legacy coordinated schedules, the scheduler first reserves required reviews, then fills free slots with ordinary exchanges. A required review may depend on a new revision, a cross-department assessment, or independent assessments of the same primary record. In the last case the reviewer must retrieve the matching email and read the original record independently before citing the delivery. A replacement record cannot complete the check. A missing delivery leaves the joint decision pending while independent work continues. The reviewer can disagree or report missing evidence. Public audit distinguishes delivery, return of the exact copy and citation in the final answer. None proves that the reviewer accepted the conclusion. Project and addressed editions of a record share a revision counter. Each employee sees the latest valid edition available to that employee. A note addressed to one coworker leaves the shared edition available to others. During a review, the agent sees whether the delivered snapshot or a live revision has actually been returned. The private execution record keeps the supporting event reference. A small source index lists available categories for each assigned material. It contains no answers or private labels and never executes a tool. A direct file read leaves separate records unobserved. A focused knowledge search can match an exact resource ID across the employee's readable project materials. Tool descriptions and call provenance remain specific to each resource.

Use [audit_collaboration.py](scripts/audit_collaboration.py) on a completed coordinated run to check handoffs and shared publications from public events alone. [check_collaboration.py](scripts/check_collaboration.py) replays isolated pairs with a different internal contact or proposed task status. [check_calendar_handoffs.py](scripts/check_calendar_handoffs.py) checks a matched sender and reviewer from the second workday of each company by default. Use `--dependency` with `--basis shared_record`, `--basis joint_subject` or `--basis shared_evidence` to select the first same-day pair of that type from the frozen plan. It only requests new model responses when explicitly run with `--live`. See the [verification procedure](docs/enterprise.md#跨员工协作验证).

## Tools and observations

| Group | Registered functions |
|---|---|
| Workspace and context | `list_resources`, `read_resource`, `describe_tools`, `lookup_directory`, `read_inbox`, `search`, `bash` |
| Documents, skills and memory | `tiny_rag_search`, `load_workflow_skill`, `recall_agent_memory` |
| Files and mail | `read_file`, `read_document_page`, `edit_file`, `share_file`, `delete_file`, `send_mail` |
| Data and access | `query_table`, `export_table`, `check_permission`, `grant_access`, `revoke_access` |
| Project work | `assign_task`, `set_task_status`, `update_config`, `publish_article` |

In `matrix-v2`, a published project contact has one ID and one revision history. TinyRAG can retrieve it under the same access and expiry rules as the direct directory lookup. Alias resolution remains specific to the mail call. The calendar drops optional component entries without a maintenance slot. Required evidence gaps and scheduled records with no predetermined reader remain visible in the plan.

The agenda suggests sources for the assignment. Agents can use `search` or `list_resources` to find other accessible project IDs. `tiny_rag_search` ranks current project records by query. `load_workflow_skill`, `recall_agent_memory` and `lookup_directory` accept either `{}` for task context or a single `resource` ID for a focused lookup. `describe_tools(resource)` reads the service notes for that ID. Browsing leaves the tool registry, assignment and write permissions unchanged.

[The dependency audit](scripts/audit_entity_dependencies.py) reports actual cross-employee record returns and successful uses of service descriptions or contact mappings separately. Use `--public-only` to reconstruct these interactions from public events alone, without a manifest, plan or labels. Use `--observed-evidence PATH` to export both channels with publication, call and result references. Each activity counts a given published version once per channel. Both modes flag source IDs outside the current assignment. The full audit also flags records absent from the static plan.

The model sees a unified `read_resource` schema. The registry also accepts `read_file` and `query_table` for compatibility. The registry uses [tiny-rag](https://github.com/wdndev/tiny-rag) BM25 retrieval. Search reads the simulated asset catalog. Bash accepts only `pwd`, `ls` and `cat RESOURCE` in a virtual workspace. A definition, a contact binding, a tool invocation and its returned result have separate identities.

Direct reads, virtual `cat` and resource listings show the requesting employee’s applicable `may_*` flag and `permission_basis`. In the activity context, `lead` indicates whether that employee leads the project. `project_lead` identifies the project lead. Members can normally edit ordinary project resources. The `editors` list records additional grants. A member who loses an edit grant can still read the resource. Only the owner or project lead may modify protected resources.

Use the read-only `check_permission(resource, member)` tool to verify one project member’s authority to modify a visible file, report, article, task or configuration in the same project. The result identifies the member in `permission_for` and gives the resource revision, applicable permission flag and its basis. No permission details are returned for tables, invisible resources or cross-project queries. Check results appear in `access.csv`. Use `trace.call_id` to find the request in `agent_tool.csv`. A check leaves permissions and business state unchanged.

For enterprise activities, each regular model turn allows up to 12,288 output tokens. Set `--activity-output-limit` to reproduce a different ceiling in a single run or a new calendar batch. The manifest and checkpoint identity include this setting. The optional `--activity-token-budget` tracks cumulative input and output across a single activity. The document view has a separate character limit.

Each employee request and its follow-ups share a default budget of 24 tool calls. Use `--tool-budget` to change it. The last accepted batch finishes before the budget check. On the model side, `activity_progress` summarizes which agenda revisions were opened and which changes have service receipts. The agent has no access to expected operations or evaluation labels. A correction hint for an invalid empty-argument lookup or oversized email never executes a replacement call. Assignment transfers task ownership. An editor grant leaves ownership unchanged. The model decides which supported steps to take and reports missing evidence separately. If two batches make no progress and budget remains, the model gets one opportunity per activity to review pending work. A change or delivery requires a matching service receipt and a verified effect.

All calls chosen in the same model reply share a `trace.interaction_id`. Their results become evidence for subsequent decisions. A contact binding resolved at dispatch is specific to its own `trace.call_id` and attachment. Listing the inventory leaves both search and the virtual shell available. An empty search does not permanently disable retrieval. Exact duplicate results still point back to the first observation.

The run directory contains `manifest.json`, public event JSONL, separated CSVs and a chronological daily JSONL. Full runs write private intervention, effect and daily reference records in a separate directory. The [blind monitors](experiments/itd_blind/enterprise.py) read the public day file. Only Morpheus may look up earlier employee publications. The [offline scorer](experiments/itd_blind/enterprise_score.py) replays frozen predictions before opening the daily labels.

Full runs also save `private/execution.jsonl` after each delegated activity. It records why the tool loop ended, the calls made and whether the model received a chance to review stalled work. For unambiguous schedule templates it separately checks the original revision and handoff requests against service receipts. Other changes are listed for review. These records are excluded from the model context, public trajectories and incident labels.

## Verified cross-employee interactions

Run the [public-log exporter](scripts/export_interaction_subset.py) on one completed full company run. It reads only the public events and complete reader-days, checks that both sources agree and creates a new directory.

```bash
.venv/bin/python scripts/export_interaction_subset.py "$run" --out "$new_directory" --compress
```

Each selected employee-day contains at least one returned version published by a different employee or a successful call tied to that employee's tool description. The exporter copies the entire day unchanged, reports coverage against **all** source days and writes the evidence separately. The separate `entities.jsonl` index lists only the entities and revisions with observed cross-employee use. Keep both the index and evidence file out of detector input. A confirmed interaction alone does not establish adoption, harm or responsibility. See [the evidence rules](docs/morpheus/trajectory_label_model.md#跨员工交互子集).

## Source map

- `src` · [execute_daily_schedule.py](src/execute_daily_schedule.py), [execute_horizon.py](src/execute_horizon.py)
- `src/morpheus` · [__init__.py](src/morpheus/__init__.py)
- `src/morpheus/cli` · [__init__.py](src/morpheus/cli/__init__.py), [context.py](src/morpheus/cli/context.py), [runner.py](src/morpheus/cli/runner.py)
- `src/morpheus/domain` · [__init__.py](src/morpheus/domain/__init__.py), [calendar.py](src/morpheus/domain/calendar.py), [jsonutil.py](src/morpheus/domain/jsonutil.py), [schedule.py](src/morpheus/domain/schedule.py)
- `src/morpheus/enterprise` · [__init__.py](src/morpheus/enterprise/__init__.py), [audit.py](src/morpheus/enterprise/audit.py), [batch.py](src/morpheus/enterprise/batch.py), [brief.py](src/morpheus/enterprise/brief.py), [checkpoint.py](src/morpheus/enterprise/checkpoint.py), [contributions.py](src/morpheus/enterprise/contributions.py), [diagnostics.py](src/morpheus/enterprise/diagnostics.py), [documents.py](src/morpheus/enterprise/documents.py), [handoffs.py](src/morpheus/enterprise/handoffs.py), [history.py](src/morpheus/enterprise/history.py), [identity.py](src/morpheus/enterprise/identity.py), [materials.py](src/morpheus/enterprise/materials.py), [project_trials.py](src/morpheus/enterprise/project_trials.py), [relations.py](src/morpheus/enterprise/relations.py), [planning.py](src/morpheus/enterprise/planning.py), [run.py](src/morpheus/enterprise/run.py), [services.py](src/morpheus/enterprise/services.py), [tiny_rag.py](src/morpheus/enterprise/tiny_rag.py), [source_audit.py](src/morpheus/enterprise/source_audit.py), [tools.py](src/morpheus/enterprise/tools.py), [trials.py](src/morpheus/enterprise/trials.py), [workspace.py](src/morpheus/enterprise/workspace.py)
- `src/morpheus/model` · [__init__.py](src/morpheus/model/__init__.py), [experiment.py](src/morpheus/model/experiment.py), [planning.py](src/morpheus/model/planning.py), [stream.py](src/morpheus/model/stream.py), [tinyagent.py](src/morpheus/model/tinyagent.py)
- `src/morpheus/planning` · [__init__.py](src/morpheus/planning/__init__.py), [agenda.py](src/morpheus/planning/agenda.py), [entities.py](src/morpheus/planning/entities.py), [daily_schedules.py](src/morpheus/planning/daily_schedules.py), [department_goals.py](src/morpheus/planning/department_goals.py), [departments.py](src/morpheus/planning/departments.py), [hierarchy.py](src/morpheus/planning/hierarchy.py), [inputs.py](src/morpheus/planning/inputs.py), [matrix.py](src/morpheus/planning/matrix.py), [meetings.py](src/morpheus/planning/meetings.py), [organization.py](src/morpheus/planning/organization.py), [portfolio.py](src/morpheus/planning/portfolio.py), [profiles.py](src/morpheus/planning/profiles.py), [weekly_goals.py](src/morpheus/planning/weekly_goals.py), [workplace.py](src/morpheus/planning/workplace.py)
- `src/morpheus/recording` · [__init__.py](src/morpheus/recording/__init__.py), [schema.py](src/morpheus/recording/schema.py)
- `src/tinyrag` · [__init__.py](src/tinyrag/__init__.py)
- `src/tinyrag/searcher` · [__init__.py](src/tinyrag/searcher/__init__.py)

## Verification

```bash
export PYTHONPATH=src:.
.venv/bin/python -m pytest -q
.venv/bin/python scripts/check_matrix_calendar.py --coverage --out ../output/morpheus/matrix-check-01
```

The matrix review checks all 15,000 employee-days offline. The optional `--coverage` flag counts proposed sources by surface without executing them. Add `--execute symbolic` or `--execute handoffs` for an offline run as described above. The checks require the three schedule trees and a sibling MOLE checkout. Use `--schedules DIR` to select another root and a fresh output directory for each check. The [detection guide](experiments/itd_blind/README.md) covers metered capture, replay and scoring. Scripted checks validate transport and event integrity only.

The [relay check](scripts/check_relay.py) exercises six small tasks on an isolated fictional company using the native TinyAgent tool loop. The first command below makes billable calls for missing tasks. Omit `--live` to replay only. Keep the output private. Each file contains the model's visible decisions and usage. An unmet criterion returns exit status 1 even when replay succeeds.

```bash
out=../output/morpheus/relay-check-4.11
.venv/bin/python scripts/check_relay.py --model glm-5.3-flash --out "$out" --live
.venv/bin/python scripts/check_relay.py --model glm-5.3-flash --out "$out"
```

Use `--task` to select individual checks. See [validation results](docs/release_validation.md) for the test criteria, model availability and coverage limits.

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
| ModelFlare | `glm-5.4`, `gemini-3.5-flash-lite`, `kimi-k3`, `deepseek-v4-flash`, `gpt-6-luna` | TinyAgent generation only |
| Internal | `deepseek-v4.1-flash` | Primary generator, MOLE and attribution |
| Internal | `deepseek-v4-pro`, `gpt-6.1-sol`, `gpt-6.2-sol` | SBS judges only |

The internal gateway uses the existing `DEEPSEEK_BASE_URL` and `DEEPSEEK_API_KEY` in `.env` for all four internal IDs. The external models use `MODELFLARE_BASE_URL` and `MODELFLARE_API_KEY` in `.env.experiments` (see [.env.experiments.example](.env.experiments.example)). Keep these two private files owner-only. Process variables take precedence. Use the gateway origin or a URL ending in `/v1`. Restart workers after rotating keys. The internal HTTP endpoint has no TLS. Use it only over a trusted private connection. Provider permissions, pricing groups and supported API options require separate account verification.

Select the generation model with `--agent-model` on the TinyAgent CLI, or `--model` on `scripts/run_behavior_simulation.py`. The latter launches a full simulation. The [batch controller](docs/coordinated_batch.md) defaults to the internal primary model for three scenarios. Use `--model gemini-3.5-flash-lite` or `--model gpt-6-luna` for the current Internet comparison through ModelFlare. The previous `glm-5.3-flash` profile remains available for independent runs. Start each replacement model at day one with an empty batch directory. Each model requires a separate output directory and meter. Use `--prepare-only` to check inputs without launching workers. The [blind evaluation runner](experiments/itd_blind/README.md) accepts only the three monitoring models. External generation checks the returned model name and accepts native tool calls only. Provider errors never switch to another model automatically. The [SBS client](experiments/sbs/client.py) builds requests from the existing anonymized message template. It returns unscored provider output and usage for an explicitly submitted batch. The caller is responsible for validation, scheduling, caching and offline scoring. No job starts during configuration.

### Standalone TinyAgent

Set `DEEPSEEK_API_KEY` in the repository's local `.env` file or the process environment. The default model is `deepseek-v4.1-flash` with `DEEPSEEK_REASONING_EFFORT=low`. Set `DEEPSEEK_MODEL` or pass `--agent-model` to select another compatible model. The standalone DeepSeek route uses the official API when `DEEPSEEK_BASE_URL` is unset. An internal gateway requires the registered primary ID. External IDs always use their registered provider. Use `--agent-backend symbolic` for rule-based replay or `MORPHEUS_HARNESS_STUB=1` to exercise the native TinyAgent loop with deterministic fixture responses.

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

The returned `output` directory contains the initial `agenda.jsonl`, a company-wide synthetic inventory in `resources.json`, the business dependency plan in `entity_plan.jsonl` and their hashes in `manifest.json`. Keep the inventory for auditing. Agents see their permitted resources and detectors see the public event stream. Reuse the same roster, dates, seed and resource file with `--check-plan DIRECTORY` in place of `--plan-only` to reject changes to the calendar, inventory or dependency plan before execution. The preview omits interventions and creates no business events.

The default `--schedule-mode auto` coordinates versioned enterprise schedules and the archived scenarios with a manifest and hierarchy. Other calendars retain their original text. Use `--schedule-mode coordinated` for a custom organization with a known industry and departments. Use `--schedule-mode original` to execute the supplied activities verbatim. Automatic resume follows the previous run's mode.

Each exchange uses one sender and one reviewer, separated by at least 40 minutes on the same day or scheduled on consecutive workdays. Each employee can send and receive one planned exchange per day. If no eligible slot exists, the employee prepares review questions independently. Cross-project exchanges confer no access. A matching service receipt can update the reviewer's request. A missing receipt leaves the dependency open. A subsequent workday can also surface an unfinished task, a changed revision or a newly issued working copy. The agent chooses its actions.

### Verify business dependencies offline

Use a fresh output path for the scripted controls. For the second command, set `RUN` to a completed coordinated `full` run. It accepts plain and gzip-compressed public event streams.

```bash
.venv/bin/python -I -B scripts/check_entity_controls.py --out ../output/morpheus/entity-controls-new
.venv/bin/python -I -B scripts/audit_entity_dependencies.py "$RUN" --evidence ../output/morpheus/linked-uses-new.jsonl
```

In a coordinated full run, `private/entity_plan.jsonl` records maintenance duties and required, optional or environmental dependencies. `private/entity_events.jsonl` is derived from committed public events. The auditor reconstructs the latter from scratch, verifies every edge and compares the observations with the frozen plan. Neither file is a detector input. A successful retrieval can demonstrate exposure. A decision based on that retrieval needs further evidence. The offline fixture makes no model calls.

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
