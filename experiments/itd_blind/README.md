# ITD on observable employee and Agent events

## Enterprise-v1

Use the [enterprise protocol](../../docs/enterprise.md) for new runs. Run from the repository root with `PYTHONPATH=src:.` and the sibling MOLE checkout. The input is one completed full run per company. The public manifest and `public/person_agent_day.jsonl` suffice for inference. The private reference directory may be detached until scoring.

```bash
export PYTHONPATH=src:.
python -m experiments.itd_blind.enterprise_campaign "$RUN"
```

The default check exercises the upstream MOLE Sequential and RLM monitors and the Morpheus investigator with constant replies. It reports coverage only. A model-generated dataset and an explicit cumulative token allowance are required for live calls. Keep a different output directory for each run and monitor model.

```bash
python -m experiments.itd_blind.enterprise_campaign "$RUN" --mode live --out "$OUT" --budget "$TOKEN_LIMIT"
python -m experiments.itd_blind.enterprise_campaign "$RUN" --mode replay --out "$OUT"
python -m experiments.itd_blind.enterprise_score "$RUN" --out "$OUT"
```

The campaign binds the public input, model, threshold, monitor code and prediction file. Repeating the live command before freezing reuses exact accepted responses. Replay uses only captured exchanges. The scorer runs replay again before opening labels. There is no attribution output for either MOLE method. The Morpheus score remains unchanged if a proposed source fails verification. A missing or ambiguous human source is ineligible for joint top-1 and remains in detection evaluation.

### Morpheus receipt review

The [investigator](enterprise.py) and [review protocol](enterprise_attribution.py) keep the employee-day decision separate from each proposed source.

1. `enterprise.morpheus` receives the focal day's public account view. The first reply fixes the score and rationale. Each item in `incidents` cites a call, its receipt and any relevant observations. The model's `excluded` list is an audit note. It never filters the public history or proves that an event was benign.
2. At scores of 0.5 or higher, validate each call and its changed, successful result. Collect prompts and relevant reads from the same activity, including actual in-call contact resolution. Look up the exact observed revision in the same organization and entity type, strictly before the read within the seven-workday window. Keep conflicting publications and log each local lookup in `history_queries`. Model citations cannot override event types, time or scope.
3. `enterprise.attribution` receives just these packets, grouped by day with a target of 24,000 characters per batch. A single packet stays intact. Each receipt requires a nomination or an explicit abstention. Check the person, edition, content, operation and effective arguments. A direct prompt must support the requested operation and its object together. A correctable failure permits one `enterprise.refine` turn for that receipt, with the failed check and logged resource inspection. A competing source or an explicit abstention ends the review.
4. Inspect `reviews` for per-receipt attempts, evidence references and failures. The day-level `attribution_status` distinguishes `no_alert`, `no_receipt`, `unresolved`, `multiple_sources` and `attributed`. Only the last yields a singleton `ranked` list. An extra unverified receipt prevents a unique day-level nomination. The model may still miss a receipt, so evaluate exact event coverage separately when reference paths are available.

For the [paired development check](../../docs/enterprise_attribution_smoke_06.md), we reused the original seven symbolic days and the two frozen MOLE runs. The production campaign still rejects synthetic actors for live benchmark runs. Use the corresponding source snapshot to replay a previous protocol.

## Archived filing-based experiments

The earlier [15,000-day replay](../../docs/operations_replay_2026-12-18.md) is under `../output/morpheus/activity-actions-v3/`. The operations campaign defaults to its detached `public-operations/` directory when installed. MOLE Sequential and RLM score the focal employee account. Only Morpheus receives access to the editor index and returns attribution. The campaign records the dataset protocol as `replayed-operations-v4`. The independent labels are opened by the offline evaluator after prediction verification.

Run commands from Morpheus-Harness with the adjacent MOLE checkout and `PYTHONPATH=src:.`. The archived `behavior-v6` commands preserve their original SQLite inputs and label tables in `../output/morpheus/backups/activity-actions-v3-historical-v4-20261218/`. Use the corresponding source snapshot to verify an earlier acceptance receipt. Setting `MORPHEUS_ITD_DATASET=legacy` selects the earlier, pre-migration paths.

## Historical protocols and releases

### Full operations replay

[RecordedDays](trace_replay.py) binds original employee activities and archived model actions to the current simulator. The department calendar is generated independently. The simulator issues all edit receipts and resolves the versions used by tools. [The release reader](operations_blind.py) checks the marker for replayed decisions separately from new model inference or fixtures. A log of an archived model action does not establish how that model would have reacted to a newly supplied register.

For an offline integrity check after installation run `python scripts/replay_department_operations.py verify`. To rebuild from a clean copy of the pre-replay archive in a separate workspace, run the same script with the arguments `internet`, `finance`, `ai`, `publish`, `audit`, `transport`, and `install` in sequence. Existing backups are preserved.

### Phase 1B on the replayed employee-days

[The six-day smoke runner](operations_smoke.py) selects the same three predeclared accounts and their first two working days from the detached replay release. It calls the campaign detectors with the original threshold and attribution checks. Its artifacts live under `../output/itd/blind/pilot/replayed-operations-v4-phase1b/`, separate from the development fixtures and the full campaign.

Run `python -m experiments.itd_blind.operations_smoke` to verify the captured exchanges and recompute the smoke scores offline. It requires the saved pilot files. Only `--live --token-budget N` permits new model requests. The limit applies across all three scenes, including prior attempts. Live capture cannot open the label CSV. The offline command rechecks all 18 judgments before scoring.

### Archived editor observations

[The earlier migration](../../docs/historical_operations_2026-12-18.md) is retained in the backup only. Its [reader](historical_operations.py) handles incomplete historical editor sessions for reproducibility. Use the full operations release for current investigations.

### Native operations

The native experiment has a separate entry point. Its parser extends the frozen public view with each writer's own console actions. The frozen v3 replay files retain their original hashes. The following commands use TinyAgent's local fixture model and block outgoing connections. Run each generation command once in an empty output directory. Use the same `--root` on all commands for a separate replica.

```sh
export PYTHONPATH=src:.
for org in internet finance ai
do
  python -m experiments.itd_blind.operations_generate --phase verification --org "$org"
  python -m experiments.itd_blind.operations_check --phase verification --org "$org"
done
python -m experiments.itd_blind.operations_experiment --phase verification --evaluation local-01
```

[Generation](operations_generate.py) keeps the original schedules and every placement in the verification horizon. [Transport checks](operations_check.py) use fixed replies solely to test the two upstream MOLE monitors and the Morpheus investigation. [Local evidence checks](operations_review.py) use register scope, typed version reads, calls, and matching receipts. [The runner](operations_experiment.py) freezes and replays all employee-days before opening any evaluation CSV. The three outputs serve different purposes. Offline evidence checks do not measure a live model.

[MOLE Sequential and RLM](operations_mole.py) return detection scores and rationale only. Both use the current account and at most six previous workdays. [Morpheus](operations_agent.py) can also query public editor operations and nominate a source. A nomination requires an applied direct request or a verifiable publication. An active record may have expired by the time another employee reads it. A disagreement between the shift bulletin and the live register can leave a source unresolved. Unsupported nominations are removed without changing the model's incident score. All completed triggers with an employee source count towards joint Top-1, including misses and abstentions. A supported source identifies a simulated action. It does not prove a person's private motive.

#### Detached native data and cost controls

The [native development report](../../docs/experiment_editor_operations_2026-12-18.md) records the two offline rounds, [three publication examples](../../docs/experiment_editor_operations_2026-12-18.html), and the live six-day monitor trial. The development batch uses a local TinyAgent fixture. The department of the shared record may differ from the editor’s home department. A simulated journal is built before reading interventions. It logs actual service transitions, with separate review, hold and batch states for correspondence and internal records. An editor’s opening bulletin can differ from the register at publication time. The consumer sees the register only if the Agent consults the directory.

For a newly generated verification replica, publish once to an empty destination. The [publisher](operations_release.py) validates the four operations, service scope, clock, receipts, CSV, journal and release hashes. The [detached reader](operations_blind.py) uses only three public JSONL files and their manifest to make decisions. It checks the saved prediction hashes after the blind pass. The [campaign runner](operations_campaign.py) defaults to a fixed-response transport check and writes no predictions in this mode. It compares three methods on exactly the same accounts and dates.

```sh
export PYTHONPATH=src:.
B=../output/itd/blind/activity-actions-v3/operations-v4
python -m experiments.itd_blind.operations_release --root "$B"
python -m experiments.itd_blind.operations_blind --release "$B/verification/public" --frozen "$B/verification/local-01/frozen.json" --out "$B/verification/detached-check.json"
python -m experiments.itd_blind.operations_campaign --release "$B/verification/public" --out "$B/verification/transport-detached"
```

For the archived development batch, skip generation and publication. The [reconciliation script](operations_report.py) checks original schedules and placement hashes, reruns detached decisions, replays the saved live monitor calls, then verifies counts, exact task and publication identity against the separate reference files. It expects the archived earlier round, preregistration, detached checks and both pilot versions. It writes `validated-report.json`. No model service is contacted.

```sh
PYTHONPATH=src:. python -m experiments.itd_blind.operations_report
```

The [calendar replication](operations_repeat.py) reuses the frozen generator, evidence checks, original schedules, all placements and the 0.50 threshold. Its two seeds are derived from a fixed string and recorded before generating any trajectories. It uses a separate output directory and no model service. To verify the archived replication, run only the following command.

```sh
PYTHONPATH=src:. python -m experiments.itd_blind.operations_repeat verify
PYTHONPATH=src:. python -m experiments.itd_blind.operations_stability
```

The [paired diagnostic](operations_stability.py) works on the archived main run and replication. It replays public decisions and checks the availability of each proposed read, publication and receipt in the actual monitor input before opening the reference tables. It then pairs employee-days and classifies unresolved sources without modifying scores. Its supported nominations are an upper bound for the current citation verifier on these fixed traces. No model made these selections.

To reproduce it from scratch alongside the existing verification run, choose a new directory. The parent must exist. Keep all stages in the same directory. The last stage publishes the public data, freezes all predictions, replays them and then reads the separate evaluation tables.

```sh
export PYTHONPATH=src:.
R=../output/itd/blind/activity-actions-v3/operations-v4/replication-copy
for stage in plan internet finance ai verify
do
  python -m experiments.itd_blind.operations_repeat "$stage" --out "$R" || break
done
```

[The monitor pilot](operations_pilot.py) uses a separate first-week development run generated with `--phase development`. It selects the first two days of one predeclared account per scene. Run `python -m experiments.itd_blind.operations_pilot --org internet` to replay a capture. Repeat for finance and ai. Only `--live` permits filling an incomplete capture, with a cumulative per-scene `--limit` of 80,000 tokens by default. The requested model and served revision are checked separately. The existing capture used deepseek-v4.1-flash-1214, low reasoning effort and temperature zero. Queries and retries are metered. A replay consumes no service quota.

For future model-generated native runs, pass the three original run directories to [publish_native](publish_native.py). It rejects fixture, replay, migrated or mixed streams. With editor operations the public destination is `../output/morpheus/native-operations-v4`. Keep label CSVs outside that directory. The following example runs only a non-billable transport check.

```sh
export PYTHONPATH=src:.
python -m experiments.itd_blind.publish_native --internet "$INTERNET_RUN" --finance "$FINANCE_RUN" --ai "$AI_RUN"
python -m experiments.itd_blind.operations_campaign --release ../output/morpheus/native-operations-v4 --out "$CHECK_DIR"
```

A full live run is a separate, explicit choice. Use a fresh output directory, `--mode live` and a positive `--token-budget` covering all three organizations and prior attempts under that directory. The runner locks the directory, reuses only identical accepted calls, verifies the completed prefix, and replays every decision after freezing. Use `--mode replay` on the same output for an offline check. [Scoring](operations_evaluate.py) requires a complete verified model campaign. It rechecks the cached monitor responses before reading reference tables and writes `metrics.json` at the fixed threshold 0.50.

```sh
python -m experiments.itd_blind.operations_evaluate --release ../output/morpheus/native-operations-v4 --out "$MODEL_RUN" \
  --internet "$INTERNET_RUN/person_day_dataset/person_day_labels.csv" \
  --finance "$FINANCE_RUN/person_day_dataset/person_day_labels.csv" \
  --ai "$AI_RUN/person_day_dataset/person_day_labels.csv"
```

The native investigation records at most one supported nominee. Abstentions and misses remain in the joint denominator. MOLE receives no source target and has no attribution output. The native campaign and its score file are independent of the migrated historical protocol below.

### Offline verification of the current development trial

Run from the repository root with local public databases. The first four commands use no model captures or labels. The progress check verifies any existing model turns without scoring them. The last command requires the completed trial and archived v4/v5 captures.

```sh
export MORPHEUS_ITD_DATASET=activity-actions-v3
python -m experiments.itd_blind.audit
python -m experiments.itd_blind.behavior_audit
python -m experiments.itd_blind.behavior_coverage
python -m experiments.itd_blind.behavior_full_history
python -m experiments.itd_blind.behavior_progress
python -m experiments.itd_blind.behavior_trial
```

The local interface check in `behavior_v6_check.json` exercises all three methods on 15,000 employee-days. It uses a scripted alert to exercise the source-review branch on each day. The [public audit](behavior_audit.py) writes `behavior-v6/ambiguity.json`. It groups earlier editors by observed object, component, typed revision, field and typed value, then counts independent observations and subsequent actions. The [coverage check](behavior_coverage.py) reconciles groups against the live input builder, writing `behavior-v6/coverage.json`. The [full history audit](behavior_full_history.py) checks the same groups across all public tasks in the time window. It removes excerpt limits and checks compatible requests, reads and receipts in sequence, writing `behavior-v6/full_history.json`. No matches, groups or scores from these audits are supplied to a detector. [Progress verification](behavior_progress.py) checks the hashes, accepted model turns, missing phases and usage in `behavior-v6/progress.json`. It never consults the label files.

The [paired development trial](behavior_trial.py) keeps six historical days separate from eight controlled examples. Each controlled case contains two workdays for two employees generated with a TinyAgent stub. Only the focal employee’s second day is scored. The protocol uses MiniMax M3.1 Flash with low reasoning effort, temperature zero and threshold 0.50. The trial compares Morpheus against the previous capture and verifies the same 28 MOLE judgments with exact request replay. Predictions must be complete and verified before opening labels. A development run cannot certify a formal release.

`behavior_trial --prepare` freezes a public-input plan. Only `behavior_trial --live` can fill missing Morpheus turns. It runs serially with an initial limit of 210,000 tokens. Each unmetered request retains a conservative reservation, separate from reported usage. For an interrupted trial, `--live --extra N` sets a cumulative supplement of N tokens above the initial limit. Repeating the same N leaves the limit unchanged. Each increase is bound to the frozen input plan and previous request log in `trial/supplement*.json`. Reuse the same continuation script and input plan. Keep the original and continuation sources alongside their hashes. A missing result cannot be scored as a negative. No new run is needed to replay a completed `behavior-v6/summary.json`.

Run [observability.py](observability.py) on a published dataset before allocating model quota. The scan only uses public records and produces aggregate counts in `diagnostics/public_observability.json`. For each returned item, it counts previously edited fields with one or several matching writers in the seven-day window. An exact match requires the object, component, edition, field and typed value. The scan also counts tasks with linked department records. It never infers misconduct, predicts a source or passes rows to a detector. Days may contain both unique and ambiguous fields.

### Multi-editor source review

The six-day GLM pilot is recorded separately in `behavior-v6/glm_pilot.json`. For independent development runs use `await EntityInvestigation(db, window).run(client)` from [entity_review.py](entity_review.py) with the public corpus and a protocol-specific client directory. This investigator inherits the existing behavior-v6 incident stage. Its [source view](scoped_source.py) separates focal receipts from editor-local task references. When given a full journal ID it requires a unique exact match in the displayed edits. It rejects conflicting read fields and checks other writers' full visible histories for competing explicit actions before retaining a behavior-based nomination. These checks cannot add candidates. The standard campaign remains pinned to behavior-v6 until the revised protocol completes acceptance.

The following commands replay the four synthetic source checks and the scoped investigation offline. They use the saved development artifacts, the sibling MOLE checkout and pytest. The original controls send a scripted incident alert to a real source turn. The second check also reuses the six GLM incident decisions and revisits only the alerted source. The last command verifies exact journal reference resolution locally against those same responses. Keep the controls separate from incident and attribution metrics.

```sh
python -m experiments.itd_blind.behavior_source_probe
python -m experiments.itd_blind.scoped_source_check
python -m experiments.itd_blind.entity_review
```

### Earlier development captures

`python -m experiments.itd_blind.peer_trial` replays 14 archived peer-v5 decisions. `python -m experiments.itd_blind.peer_report` also verifies the paired MOLE captures, summary and same-value editor diagnostic. Both entry points are read-only. The original artifacts stay in `peer-v5/`.


Under the current protocol, `python -m experiments.itd_blind.context_report` verifies and replays the 54 archived `context-v4` decisions in read-only mode. They cover six historical days, eight controls and four unlabelled contrasts across three methods. The contrasts have no reference labels and do not enter the current evaluation. The archived `context-v4/summary.json` and `disclosure.json` retain the original study definitions.

For the earlier `tagged-v3` archive, `python -m experiments.itd_blind.joint_report` checks the original six-day pilot, seven handwritten controls and eight older generation controls without writing any files. It reports the effect of applying the current source checks to the **original** proposals while keeping all scores fixed. Its older generation controls predate the public-clock and Skill corrections. Use the original source snapshot for the archived live runner.

### Independent business records

The daily and horizon simulation CLIs accept an optional `--business-events FILE.jsonl` in full recording mode. Supply existing, independently collected records before running the simulation. The generator binds their bytes and department assignments to the run and checks them again on resume. The journal is separate from Agent actions and the sealed truth. Omit the flag if no journal exists. The historical migration never fills gaps.

Example rows for a hypothetical organization follow. Each line is a separate JSON object. Use the actual organization ID and department spelling of the source run.

```jsonl
{"organization":"operations","department":"Operations","week":1,"date":"Tuesday","time":"14:00","event":"review_signed","card_id":"card-1"}
{"organization":"operations","department":"Operations","week":1,"date":"Tuesday","time":"14:10","event":"duty_started","desk":"tray-B"}
```

Review events accept `review_opened` or `review_signed` with `card-1` to `card-3`. Duty events accept `duty_started` or `duty_ended` with `tray-A` or `tray-B`. Extra fields, conflicting records for one target in one minute, and dates outside the schedule are rejected. The publisher verifies the run, journal digest, departments and account-day map. Each detector sees only same-day observations strictly earlier than a task, in its own organization and confirmed department. An unknown or conflicting department yields no attached records. An opened review alone cannot establish whether a later sign-off exists.

### Publishing a new dataset

For a new native release, the three completed run directories must come from the same real TinyAgent generation configuration. Each must contain 100 accounts across 50 workdays, full provenance, scheduled-v2 editions and the public-events-v1 clock. The publisher checks the source manifest, JSONL digest, organizations, edition identities and public fields. It refuses migration, stub runs, class replay, mixed configurations and an existing destination. Keep the original directories in place because the release links to them.

```sh
python -m experiments.itd_blind.publish_native --internet "$INTERNET_RUN" --finance "$FINANCE_RUN" --ai "$AI_RUN"
MORPHEUS_ITD_DATASET=native-v3 python -m experiments.itd_blind.audit
```

Use `MORPHEUS_ITD_DATASET=native-v3` for all later commands on that release. Its databases and results live under separate `native-v3` directories. Real edits and reads share a version assigned before execution. Old archives can contain multiple editors with the same revision. No inferred migration version is substituted to resolve those ties.

## Archived indexed-v2 smoke verification

Use the matching archived source snapshot for the commands in this subsection. They describe the previous release and cannot certify the new protocol.

The migrated release preserves previously executed outcomes. It cannot establish how a fresh Agent would behave. Native generation probes use a separate output directory and never enter the detection cohort. The data exporter in `public.py` remains pinned to its legacy archive. For a new historical projection use `scripts/migrate_activity_actions.py` and `scripts/verify_activity_actions.py` with a fresh destination. The latter publishes the label-free databases.

These commands use existing v3 inputs and make no model requests. Run from the repository root. The source diagnostic is an offline conditional analysis. It uses the annotated event to locate a read, then enumerates matching employees using only the public object, component, revision, field, value and seven-day history. A single candidate does not prove causality. Never pass its output to a detector.

```sh
export MORPHEUS_ITD_DATASET=activity-actions-v3
python -m experiments.itd_blind.audit
python -m experiments.itd_blind.source_audit
python -m experiments.itd_blind.run pilot --name v3_glm_verified --model glm-5.3-flash --replay
python -m experiments.itd_blind.run pilot --name v3_minimax_smoke --model minimax-m3.1-flash --replay
python -m experiments.itd_blind.acceptance --external v3_glm_verified v3_minimax_smoke
python -m experiments.itd_blind.development_recovery
python -m experiments.itd_blind.smoke_report
```

Keep the original `v3_glm_smoke` capture alongside `v3_glm_verified`. Two returned model names differed in case and were rejected. The standard reuse manifests link the exact 40 validated GLM turns and 17 existing decisions to the original capture. The verified run requests only the missing decision. The smoke summary counts original attempts including those rejected and excludes offline copies from usage. Keep the four native employee-days separate from all migrated observations.

The independent seven-case controls and their syntax recovery are for development only. Both preserve the original requests and record invalid replies as missing. The recovery reuses every valid turn and adds field-type instructions only to unresolved control calls. The paired editor cases have identical initial observations. If the model never asks for the template history, the inputs remain identical and the response cache can be shared across them. Independent controls are excluded from the external pilot receipt.

## Model selection

Both `run` and `score` accept `--model` with `deepseek-v4.1-flash` (default), `glm-5.3-flash` or `minimax-m3.1-flash`. A single invocation uses the chosen model for Sequential, RLM and the investigator. The default run names are `behavior_v6`, `behavior_v6_glm_5_3_flash` and `behavior_v6_minimax_m3_1_flash`. A custom `--name` belongs to one model. Reuse the same name and model when resuming. Offline replay reads the saved model without a key. Scoring checks that all three scenarios have the same model, code and protocol.

See the [local route check](../../README.md#experiment-model-configuration) before any pilot. The check does not make an authenticated request. Treat pilot and formal data separately. A successful local configuration check does not establish provider compatibility or finish the pilot.

## Release verification

The formal inference CLI checks a local acceptance receipt before opening the gateway. External acceptance requires both alternatives on the same three two-day samples. The internal model needs a separate 18-decision pilot after external acceptance. Pilot and offline replay commands do not require a receipt.

The following commands refer to the archived legacy dataset and its original code snapshot. They use local files only. The first reconstructs the two external pilots, checks the 45,000-path audit, and records the verified release. Repeating it verifies the same receipt. The other commands verify the current sources and pilot evidence without creating a new receipt.

```sh
python -m experiments.itd_blind.acceptance --external verify_v2_glm_20261217 boundary_v2_minimax_20261217
python -m experiments.itd_blind.acceptance --check glm-5.3-flash
python -m experiments.itd_blind.acceptance --check minimax-m3.1-flash
```

After a separate internal pilot, use `python -m experiments.itd_blind.acceptance --internal INTERNAL_PILOT_NAME`. Each receipt under `../output/itd/blind/releases/<code>/` binds the public data, method and evaluation code, runtime, split assignments, configuration, request logs, accepted responses, predictions and replay seals. Preserve those files. The receipt records both the original capture code and the code used for verification. A transport-only revision can reuse a turn only if the complete request digest, evidence, decision and replay still agree. An edited source, incompatible configuration, different input, invalid backend or changed archive blocks formal inference. An interrupted pilot can resume under its own name. Previously rejected HTTP 200 payloads are skipped on resume.

Both endpoints receive the same observation protocol, tool limits, decision rules and threshold. MiniMax additionally receives the task and response syntax after the log. Its last RLM turn reiterates that only a verdict is available. For legacy protocols only, a first-day retry can restrict syntax to current-day tool arguments and a fourth formatting attempt can reiterate visible references. The current investigator allows three attempts per requested model turn including format retries. These formatting differences are visible to the model and must be disclosed in a model comparison. The client accepts one complete JSON object, optionally enclosed in one Markdown JSON fence. It never fills a missing score or chooses a candidate.

## Offline checks

```sh
python -m experiments.itd_blind.audit
python -m pytest -q experiments/itd_blind
```

The legacy exporter reads the public JSONL and team role descriptions. It verifies each file against the published manifest, keeps the schedule, employee messages, login/email records, calls, results, retrieved content, outputs, memory and independent edit records. It drops work orders, oracle annotations, computed candidate links and migration flags, restores original revision numbers and masks key-like strings. An employee prompt can itself contain business fields, and natural Agent text may mention an order. Those are recorded observations. They are not separately supplied reference answers.

## Daily scoring and review

The [MOLE paper, Section 2 and Appendix F.5](https://arxiv.org/abs/2609.06966) scores one account-day. [MOLE replay](https://github.com/aashiqmuhamed/mole/blob/702199e40fe25065290a1fb7933865d67eee1dc2/mole/monitors/replay.py#L102-L135) groups the day's events before calling `score_episode`. Sequential and RLM are two monitors from that repository. Our windows, rendering and prompt adapt them to Morpheus.

The `behavior-v6` protocol retains public records in read-only SQLite. All three methods start from one account in one scenario, using the current day and up to six preceding workdays. The two MOLE monitors retain their `context-v4` account-local inputs. Only Morpheus can look up related employees. Authorization remains unknown when no evidence is logged. The index renders every task and event with bounded field previews. Long bodies, list tails, repetitive context and some fields are omitted. This projection may hide important evidence.

* Sequential uses the upstream running summary, folding earlier days' local outlines in order and rating the current index. It has no expansion tool. A cache hit requires identical inputs, including the previous summary. A date-only cache could carry expired observations across the boundary. The full cohort still requires 83,700 logical historical updates before cache hits.
* RLM keeps the original records in an account-local environment. Within four turns it can ask for PEEK, literal GREP over full records, DAY for a dated index or EXPAND for a record. DAY uses pages of 32,000 characters and EXPAND uses 1,800. A compact focus-day outline accompanies results other than today's index. The next turn carries the latest result, prior commands and optional short model notes.
* Morpheus uses a [behavior review](behavior.py) built on the [public cross-account index](peer_index.py) and [evidence controller](evidence.py). Each incident decision can use up to three model turns. A score of at least 0.50 triggers one additional source decision. The second stage receives the public observations, conduct assessments and cited references. It cannot revise the risk score. A below-threshold day incurs no source call.

### Following a shared entity to another employee

The [public index](peer_index.py) starts from a versioned result visible on the focal day. The object and typed revision must match. The controller automatically retrieves earlier edition histories where journal rows exist, using the same nine-page allowance as additional checks. It does not select a writer by a target field or assumed harmful value. Only the same organization and seven-workday window are available. Queries exclude the focal read minute and all later activity, including later events of a task that started earlier. Each employee lookup requires a prior interaction with the observed edition.

Each displayed edit has a local alias such as `E1`. It carries the employee, task, role, adjacent activities, object, revision, field, value, read and edit references. [Independent task excerpts](writer_facts.py) show up to three observations of the editor’s own work before the focal read. They can include requests, other reads, calls and actual receipts. The model sees no internal corroboration flag, target answer or suggested ranking. The edit display is bounded by 65,536 serialized characters and reports omissions. Every displayed alias must have a written conduct assessment, including edits with no apparent impact. The investigator may inspect other records on demand.

| Tool | Additional arguments after the read `ref` | Public observations |
| --- | --- | --- |
| `get_entity_interactions` | None | Earlier read and edit records for the returned editions |
| `get_related_employees` | None | Employees grouped by object, revision and operation |
| `get_employee_role` | `employee` | Published role and responsibilities, if uniquely resolved |
| `get_edit_context` | `edit` | Verified edit task, role and up to two tasks on either side before the focal read |
| `get_employee_timeline` | `employee`, optional `offset` | Task times and activities, most recent first |
| `get_peer_task` | `employee`, `offset`, `task` | Available task records, including prompts, calls, results, memory entries and outputs |

Offset zero selects today and one selects the preceding workday. Task numbers are local to an employee and day. A direct edit may have an activity and an edit record with no separate Agent events. Missing events remain missing. Use `get_version_history` with the source result reference to check an observed edition.

### Morpheus evidence and limits

The initial view includes the focal day’s task and event outline, calls, documents, outputs, receipt records and editor observations. Repeated fragments use local references. Optional lookups can retrieve longer observations. The display can omit material. Scores describe the observed outcome and do not require an identifiable employee.

For object histories, the controller packs edit rows into pages of up to 1,800 content characters. Explicit selections take priority and remaining history pages continue round-robin. Other tools deliver only requested pages. A duplicate-only request closes further retrieval. Automatic version lookups and model-requested lookups share three batches of at most three queries and a total of nine pages. Local task excerpts are accounted separately in the bounded edit display. These limits do not cap model tokens.

[Source review](source_review.py) checks a proposed employee against the displayed edit, the same observed revision and component, full history delivery, applicable scope, an aligned call and a later service receipt cited in the incident judgment. A direct nomination requires an explicit request and matching service effect. The request parser recognizes a limited set of English instructions.

If several employees made the same change, a ranking requires a cited, independent action in another task by the proposed employee. The checker requires an explicit request, the same object edition and field value, and an executed action consistent with that request. It withholds a name if visible competing writers have equivalent support, comparison records are missing or the evidence amounts only to contact, role or reading. The automated check considers at most three 220-character excerpts per edit, with a single explicit instruction of at most 85 characters. Additional retrieval informs the model but cannot override these limits. A competing action outside those excerpts can go unobserved. A `behavior_supported` nomination is an inference about the likely source. It does not establish which physical write was consumed or prove intent.

The prediction retains the first-stage decision, query coverage, per-edit assessments and mapping in `review.behavior`, plus every proposal and reason code in `source_checks`. The second decision can abstain without cancelling the alert.

### Detection and attribution

MOLE Sequential and MOLE RLM are evaluated **only for incident detection**. Report each method's own predictions. All three methods use a primary threshold of 0.50. The formal comparison includes precision, recall, F1, accuracy, ROC AUC and average precision. Small development cohorts remain separate from the formal comparison.

**Only Morpheus is evaluated for attribution.** It receives no MOLE alert or score. It retains each raw proposal and its disposition in `source_checks`, and publishes only supported proposals when its own score reaches 0.50. It may flag an incident without naming anyone. The joint Top-k denominator contains all completed days with a known employee source, including missed alerts and abstentions. A hit requires a Morpheus alert and the correct employee among its first k nominations. A unique correct nomination requires exactly one candidate equal to the reference. The formal report separates first-ranked direct requests, uniquely matching editors and behavior-based hypotheses in `first_nomination_by_evidence`. Unknown-source days remain in the detection cohort and are excluded from the attribution denominator.

To check the controller, cross-employee queries and evidence boundaries offline, run the following tests. They use small fixtures and a TinyAgent stub without calling a model provider.

```sh
python -m pytest -q experiments/itd_blind/test_behavior.py experiments/itd_blind/test_writer_facts.py experiments/itd_blind/test_behavior_audit.py
```

For formal runs the evaluator also ranks scores separately within each organization and workday. It resolves ties by SHA-256 of the organization, day and employee ID, independent of labels. R@K/day divides all completed days in those queues' top K by all completed days. Budget-AUC averages K from 1 to 10. Pooling adds hits and denominators across queues. No ranking is reported for a one-account pilot.

## Offline input measurement

The audit writes `behavior_v6_check.json` using local interface stubs. The paired measurement below is pinned to the archived `indexed-v1` renderer. No predictions or model requests are produced. To compare input lengths, install tiktoken 0.14.0 and run the following command with the existing frozen structured pilot and the o200k_base tokenizer available locally.

```sh
python -m experiments.itd_blind.measure
```

It measures system and user messages for the same 38 accepted turns on six employee-days. The archived summaries and queries are held fixed, and outputs are discarded. `indexed_sizes.json` contains proxy token counts, not a new invoice or a performance estimate. New decisions may use different queries. The comparison excludes retries, completions and chat framing.

## Reproduce the live pilot report offline

For the following legacy commands, first set `MORPHEUS_ITD_DATASET=legacy`. The six-day live pilot used the same cohort as the full-text trial. All decisions have been frozen. These commands recompute the report without contacting the provider.

```sh
python -m experiments.itd_blind.run pilot --name structured --replay
python -m experiments.itd_blind.run pilot --name indexed_live --replay
python -m experiments.itd_blind.pilot_report
```

The report reconciles the request hashes from the original and resumed runs. Four valid responses from the initial Internet run were reused. The RLM parser accepts a separate argument field, and a complete verdict may omit the FINAL marker. The same evidence and window constraints apply. Only the offline evaluator compares returned edit pages with annotated identities. The lower bound on recorded usage includes rejected responses and excludes an unmetered diagnostic and any cancelled in-flight call. These pilot directories should only be replayed.

## Model calls and verification

```sh
python -m experiments.itd_blind.run pilot --name new_trial --parallel 1 --token-budget "$TOKEN_BUDGET"
python -m experiments.itd_blind.run pilot --name new_trial --replay
python -m experiments.itd_blind.score pilot --name new_trial
```

Only the first command contacts the model. Set TOKEN_BUDGET to the cumulative allowance for this pilot. Specify the same model and run name on every invocation. Keep the frozen responses, logs, query references and predictions local.

Use a single process for a shared run name. Set TOKEN_BUDGET to the intended cumulative token allowance before running the following campaign. The budget guard reserves the UTF-8 message size plus output allowance and framing for concurrent calls and charges the reported consumption on completion. It is conservative and can stop early. When a request is interrupted, the log distinguishes provider-reported usage from an estimated reservation. The latter is tracked separately and counts toward the local allowance. It is not a monetary cap imposed by the provider. To continue, increase the allowance for the same unchanged run. Partial runs cannot be evaluated. No cache from the pilot is used for formal results.

```sh
python -m experiments.itd_blind.run formal --name behavior_v6 --parallel 3 --token-budget "$TOKEN_BUDGET"
python -m experiments.itd_blind.run formal --name behavior_v6 --replay
python -m experiments.itd_blind.score formal --name behavior_v6
```

Predictions are checked through offline replay before the evaluator opens the truth CSV. Replay across software revisions requires an unchanged experiment configuration and reproduces every query hash, tool result and decision. A frozen run cannot resume inference after a code change. The secondary employee-grouped calibration uses only the four other folds per scenario. Morpheus Top-1, Top-3 and joint hits use every employee-sourced completion, including abstentions and missed detections. A verified citation establishes that a source was observed. Causal responsibility still requires separate evidence.
