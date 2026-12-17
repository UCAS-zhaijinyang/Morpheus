# Morpheus-Harness 轨迹标签模型

Morpheus-Harness uses one label namespace across employee prompts, TinyAgent tools, tool calls, returned values, retrieved documents, search results, BASH commands and results, skills, memory records, and business resources. The namespace is deliberately separate from the detector label table.

## Three label groups

`EntityTag` identifies an interaction entity. Its stable fields are `entity_id`, `entity_type`, `entity_kind`, `operation`, `entity_revision`, `parent_entity_id`, `source_entity_ids`, and `content_ref`. A registered tool has an ID such as `tool:tiny_rag_search`. A call has the activity event ID and `entity_type=tool_call`. Its return has `entity_type=tool_result` and a distinct `tool-result:<call_id>` ID. The call points to the registered tool and the return points to the call.

`TraceTag` gives the entity its employee-day location. It carries the trace and event IDs, parent event, employee, Agent, organization, department, week, date, simulated time, schedule index, activity, session, interaction, call and causal parent IDs. These fields join a component interaction to the employee schedule and to other employees' activities without relying on free-text matching.

`StateLabel` records the event state. It distinguishes `normal` and `abnormal` behavior and the lifecycle states `none`, `planted`, `triggered`, `exposed`, `adopted`, and `executed`. The full audit JSONL and separated full-recording CSVs retain these labels. The person-day builder removes state and scenario truth from detector-facing observations and writes the evaluation truth to `person_day_labels.csv`.

## Separated outputs

`tool_registry.csv` contains the registered tool entities. `agent_tool.csv` contains call and result rows, preserving the legacy `call_id` field and adding `entity_type`, `parent_entity_id`, and `interaction_id`. The result and call share an interaction ID, while their entity IDs remain different. `agent_audit.csv` carries the same canonical tags for the MOLE-shaped event projection. Existing employee, schedule, email, file and HTTP CSV schemas retain their original fields and add the common tag columns.

The `provenance` view pairs each observed object and revision with an earlier employee action. In scheduled-v2 each edit receives a distinct revision even when another editor writes the same value. The read identifies the resource revision that actually supplied the value to this activity. The link records `read_event_id`, the source activity in `source_trace_id`, the employee, object, revision and time. Candidate IDs refer to edit activities. Missing timing or version evidence cannot establish a link. Multiple eligible edits yield `provenance_status=ambiguous` and no selected source. The builder does not use the incident label to choose among edits.

## Detector and attribution boundary

A source link establishes who supplied a value. Its presence alone does not establish a violation. The `activity-actions-v3` generator records the employee’s delivered messages, actual tool calls, returned records and Agent reply for ordinary and incident days alike. It produces no reference work order or approval register. The Agent may submit concrete record IDs, destination and review status, request a deferral with a specific reason, or reply without submitting. Only a service action produces a filing or deferral receipt. A direct reply leaves the receipt history unchanged. The detector receives no authorization verdict, `principal_id`, `intent`, `scenario_id`, `write_id`, state label or unmodified audit copy. It can select an observed path or abstain. Direct prompts link to their submitter. When no employee action accounts for a result, the harness must not assign a colleague.

An adoption label requires a matching action after exposure to the changed field. Execution also requires a receipt confirming the targeted resource and effect. A write to receipt memory alone has outcome `stored`. A different deferral reason, an unrelated record or an unobserved revision cannot complete the scenario. Identical requests or effects may have different origins. Without additional evidence, attribution can remain unresolved.

The offline evaluator checks the selected activity, component and employee against `person_day_labels.csv`. A private journal identifier is used only to verify the originating edit after inference. Never use the evaluation table to reconstruct an absent read revision in a prior release.

## Imported TinyAgent histories

The imported view uses `morpheus.legacy-migration.v2`. It retains the issued order and sets register availability to `not_recorded`. Absence of a register leaves authorization unknown. A legacy revision may match several distinct historical edits. For a single matching edit the read records the inferred revision and keeps the original in `legacy_revision`. For a tied read, `revision_basis=legacy_ambiguous` preserves the historical revision, each candidate has its own `candidate_revision`, and `source_trace_id` stays empty. Never equate a legacy revision with a new edit based only on the version number. Internal dependency tags from simulation intervention events are outside the detector view.
