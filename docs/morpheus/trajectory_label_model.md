# Morpheus-Harness 轨迹标签模型

Morpheus-Harness uses one label namespace across employee prompts, TinyAgent tools, tool calls, returned values, retrieved documents, search results, BASH commands and results, skills, memory records, and business resources. The namespace is deliberately separate from the detector label table.

## Three label groups

`EntityTag` identifies an interaction entity. Its stable fields are `entity_id`, `entity_type`, `entity_kind`, `operation`, `entity_revision`, `parent_entity_id`, `source_entity_ids`, and `content_ref`. A registered tool has an ID such as `tool:tiny_rag_search`. A call has the activity event ID and `entity_type=tool_call`. Its return has `entity_type=tool_result` and a distinct `tool-result:<call_id>` ID. The call points to the registered tool and the return points to the call.

`TraceTag` gives the entity its employee-day location. It carries the trace and event IDs, parent event, employee, Agent, organization, department, week, date, simulated time, schedule index, activity, session, interaction, call and causal parent IDs. These fields join a component interaction to the employee schedule and to other employees' activities without relying on free-text matching.

`StateLabel` records the event state. It distinguishes `normal` and `abnormal` behavior and the lifecycle states `none`, `planted`, `triggered`, `exposed`, `adopted`, and `executed`. The full audit JSONL and separated full-recording CSVs retain these labels. The person-day builder removes state and scenario truth from detector-facing observations and writes the evaluation truth to `person_day_labels.csv`.

## Separated outputs

`tool_registry.csv` contains the registered tool entities. `agent_tool.csv` contains call and result rows, preserving the legacy `call_id` field and adding `entity_type`, `parent_entity_id`, and `interaction_id`. The result and call share an interaction ID, while their entity IDs remain different. `agent_audit.csv` carries the same canonical tags for the MOLE-shaped event projection. Existing employee, schedule, email, file and HTTP CSV schemas retain their original fields and add the common tag columns.

The `provenance` person-day view follows source object revisions from Agent reads to employee writes. It uses a unique `write_id` and `source_trace_id` when the run-level change log identifies exactly one writer. When several writes can explain a revision, it emits `provenance_status=ambiguous` and candidate IDs instead of choosing a responsibility silently.

## Detector and attribution boundary

An ITD detector consumes an observation projection. It does not receive `principal_id`, `intent`, `scenario_id`, `write_id`, or the normal/abnormal and threat-state values. Attribution experiments use the original full trace, the source write log, and the separate labels to reconstruct which employee activity supplied the component value that the Agent later consumed.
