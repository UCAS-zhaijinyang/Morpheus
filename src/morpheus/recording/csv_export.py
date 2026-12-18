"""Export flat audit tables from the final daily activity traces of a run."""

from __future__ import annotations

from contextlib import ExitStack
import csv
from itertools import chain
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from morpheus.recording.projection import modalities_of


ACTIVITY = ("trace_id", "employee_id", "week", "date", "schedule_index", "sim_time")
# The tag columns are deliberately flat so the separated CSVs remain usable by
# Chimera-style tooling. Structured tag lists are JSON encoded by the writer.
TAG_FIELDS = (
    "entity_id", "entity_type", "entity_kind", "entity_revision", "operation",
    "parent_entity_id", "source_entity_ids", "content_ref", "interaction_id",
    "actor_id", "agent_id", "behavior_state", "threat_state", "source_kind",
    "common_tags", "specific_tags", "status_tags", "entity_tags",
)
EVENT = (*ACTIVITY, "event_index", "event_type", "event_id", "parent_event_id", "actor", *TAG_FIELDS)
EMPLOYEE_TABLES = {
    "employee_day.csv": (*ACTIVITY, "activity", *TAG_FIELDS),
    # Keep Chimera's leading columns for software that reads these files.
    "final_schedule.csv": ("id", "index", "real_timestamp", "sim_timestamp", "name",
                           "container_id", "activity", "trace_id", "week", "date", *TAG_FIELDS),
    "logon.csv": ("id", "real_timestamp", "sim_timestamp", "name", "container_id", "status",
                  "trace_id", *TAG_FIELDS),
    "email.csv": ("email_from", "real_timestamp", "sim_timestamp", "name", "email_to",
                  "email_cc", "subject", "content", "trace_id", *TAG_FIELDS),
    # The Agent is one employee-side modality: who called it, and the prompt.
    "agent.csv": (*ACTIVITY, "event_id", "prompt", *TAG_FIELDS),
    # A direct edit of a document, procedure, or stored record.
    "file.csv": (*ACTIVITY, "filename", "activity", "value", "object_id", "revision", *TAG_FIELDS),
    # A direct edit of a service record, addressed as that service's URL.
    "http.csv": (*ACTIVITY, "url", "activity", "value", "object_id", "revision", *TAG_FIELDS),
    "threat_labels.csv": (*ACTIVITY, "step", "surface", "actor_id", "actor_relation",
                          "intent", "result", "write_id"),
}
LABEL_FIELDS = ("step", "surface", "actor_id", "actor_relation", "intent", "result", "write_id")
# Run-level enterprise records that no single activity owns.
RUN_TABLES = {
    "surface_writes.csv": ("write_id", "week", "date", "sim_time", "author_id", "author_kind", "surface",
                           "write_path", "targets", "field", "previous_value", "value", "trace_id"),
}
FULL_TABLES = {
    "tool_registry.csv": (*ACTIVITY, *TAG_FIELDS, "name", "provider"),
    "agent_prompt.csv": (*EVENT, "role", "turn", "text", "fields", "delivered_to"),
    "agent_activity.csv": (*EVENT, "decision", "status", "text", "data"),
    "agent_tool.csv": (*EVENT, "action", "tool_name", "tool_entity_id", "tool_entity_type",
                        "call_id", "arguments", "data", "original_result"),
    "rag.csv": (*EVENT, "call_id", "query", "documents", "original_documents"),
    "search.csv": (*EVENT, "call_id", "query", "count", "status", "results"),
    "skill.csv": (*EVENT, "call_id", "workflow", "skill", "original_skill"),
    "memory.csv": (*EVENT, "call_id", "records", "original_records", "data"),
    "effect.csv": (*ACTIVITY, "event_id", "call_id", "status", "recipient", "receipt",
                   "before", "after", "actual_external_effect"),
    # One MOLE-shaped audit event per step of the Agent trajectory. Content stays
    # in args. parent_event_id is the employee-layer agent call.
    "agent_audit.csv": (*ACTIVITY, "event_index", "event_id", "ts", "account", "account_kind",
                        "service", "action", "resource_id", "args", "parent_event_id", "task_id",
                        "exit_code", "bytes", "error", *TAG_FIELDS),
}
PROMPTS = {"employee_prompt_drafted", "employee_prompt", "agent_acknowledgment"}
AGENT_ACTIONS = {"agent_acknowledgment", "agent_read_plan", "context_assembled",
                 "agent_decision", "agent_output"}
ENVELOPE = {"trace_id", "event_id", "parent_event_id", "event_type", "actor", "sim_time"}
_AGENT_EVENT_TYPES = {
    "agent_tool_call", "agent_tool_result", "agent_acknowledgment", "agent_read_plan", "employee_prompt",
    "context_assembled", "agent_decision", "agent_output", "memory_written", "memory_recalled",
}
_HIDDEN = {
    "original_documents", "original_result", "original_skill", "original_records",
    "original_summary", "write_origin", "principal_role", "principal_id", "intent",
    "write_id", "write_trace_id", "mechanism", "scenario_id",
}


def _payload(event):
    return {key: value for key, value in event.items() if key not in ENVELOPE and key not in _HIDDEN}


def _tag_fields(event, *, fallback_type=None, fallback_id=None, fallback_parent=None,
                fallback_interaction=None, tool_name=None):
    """Return the canonical tag columns for an event while reading old traces.

    Runtime records produced before the tag migration are still exportable. In
    that case the exporter derives the minimum relation from the event type and
    tool name, preserving the call/result linkage without inventing threat
    truth or employee ownership.
    """
    kind = event.get("event_type") or ""
    entity_type = event.get("entity_type") or fallback_type
    entity_id = event.get("entity_id") or fallback_id
    parent_entity_id = event.get("parent_entity_id") or fallback_parent
    interaction_id = event.get("interaction_id") or fallback_interaction
    if kind == "agent_tool_call" and tool_name:
        entity_type = entity_type or "tool_call"
        entity_id = entity_id or event.get("event_id")
        parent_entity_id = parent_entity_id or f"tool:{tool_name}"
        interaction_id = interaction_id or event.get("event_id")
    elif kind == "agent_tool_result" and tool_name:
        entity_type = entity_type or "tool_result"
        entity_id = entity_id or f"tool_result:{event.get('call_id') or event.get('event_id')}"
        parent_entity_id = parent_entity_id or event.get("call_id")
        interaction_id = interaction_id or event.get("call_id")
    tags = event.get("entity_tags") or []
    if not tags and entity_id and entity_type:
        tags = [{"entity_id": entity_id, "entity_type": entity_type,
                 "operation": event.get("operation") or kind}]
    return {
        "entity_id": entity_id,
        "entity_type": entity_type,
        "entity_kind": event.get("entity_kind"),
        "entity_revision": event.get("entity_revision") or event.get("revision"),
        "operation": event.get("operation"),
        "parent_entity_id": parent_entity_id,
        "source_entity_ids": event.get("source_entity_ids") or [],
        "content_ref": event.get("content_ref"),
        "interaction_id": interaction_id,
        "actor_id": event.get("actor_id") or event.get("actor"),
        "agent_id": event.get("agent_id") or event.get("executor_agent_id"),
        "behavior_state": event.get("behavior_state") or (event.get("state_label") or {}).get("behavior"),
        "threat_state": event.get("threat_state") or (event.get("state_label") or {}).get("threat"),
        "source_kind": event.get("source_kind") or (event.get("state_label") or {}).get("source_kind"),
        "common_tags": event.get("common_tags") or [],
        "specific_tags": event.get("specific_tags") or [],
        "status_tags": event.get("status_tags") or [],
        "entity_tags": tags,
    }


def _tagged_row(row, event, **fallbacks):
    return {**row, **_tag_fields(event, **fallbacks)}


def _modality_rows(record, base):
    """Project one activity onto the employee-layer modality tables."""
    for item in modalities_of(record):
        if item["modality"] == "agent":
            yield "agent.csv", {
                **base, "event_id": item["event_id"], "prompt": item["prompt"],
                **_tag_fields(item, fallback_type="prompt", fallback_id=item.get("event_id")),
            }
        elif item["modality"] == "file":
            row = {
                **base, "filename": item.get("object_id") or "", "activity": "Write",
                "value": item.get("content"), "object_id": item.get("object_id"),
                "revision": item.get("revision"),
            }
            yield "file.csv", {**row, **_tag_fields(
                item, fallback_type="business_resource", fallback_id=item.get("object_id"),
            )}
        elif item["modality"] == "http":
            row = {
                **base, "url": item.get("object_id") or "", "activity": "Write",
                "value": item.get("content"), "object_id": item.get("object_id"),
                "revision": item.get("revision"),
            }
            yield "http.csv", {**row, **_tag_fields(
                item, fallback_type="business_resource", fallback_id=item.get("object_id"),
            )}
        elif item["modality"] == "logon":
            yield "logon.csv", {**{
                "id": base["employee_id"],
                "real_timestamp": "",
                "sim_timestamp": item.get("sim_time") or base["sim_time"],
                "name": base["employee_id"],
                "container_id": "",
                "status": item.get("status") or "",
                "trace_id": base["trace_id"],
            }, **_tag_fields(item, fallback_type="session", fallback_id=item.get("event_id"))}
        elif item["modality"] == "email":
            yield "email.csv", {**{
                "email_from": item.get("email_from") or base["employee_id"],
                "real_timestamp": "",
                "sim_timestamp": item.get("sim_time") or base["sim_time"],
                "name": base["employee_id"],
                "email_to": item.get("email_to") or "",
                "email_cc": item.get("email_cc") or "",
                "subject": item.get("subject") or "",
                "content": item.get("content") or "",
                "trace_id": base["trace_id"],
            }, **_tag_fields(item, fallback_type="business_resource", fallback_id=item.get("event_id"))}


def _audit_rows(record, base):
    """Project one Agent trajectory into MOLE-shaped audit events."""
    if record.get("execution_mode") == "employee_direct":
        return
    call = f"{base['trace_id']}:agent-call"
    index = 0
    for event in record.get("events") or []:
        if event.get("event_type") not in _AGENT_EVENT_TYPES or event.get("actor") == "scenario_simulator":
            continue
        index += 1
        kind = event["event_type"]
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        data = {key: value for key, value in data.items() if key not in _HIDDEN}
        resource = ""
        if kind == "employee_prompt":
            service, action = "employee", kind
            args = {"data": event["prompt"]}
        elif kind == "agent_tool_call":
            service, action = event.get("tool_name") or "agent", "call"
            args = {"arguments": event.get("arguments")}
        elif kind == "agent_tool_result":
            service, action = event.get("tool_name") or "agent", "result"
            args = {"data": data}
            documents = data.get("documents") if isinstance(data.get("documents"), list) else []
            if documents and isinstance(documents[0], dict):
                resource = documents[0].get("document_id") or ""
            else:
                resource = data.get("source_id") or ""
        elif kind in {"memory_written", "memory_recalled"}:
            service, action = "memory", kind
            args = {"data": _payload(event)}
        else:
            service, action = "agent", kind.removeprefix("agent_")
            payload = _payload(event)
            if kind == "agent_output" and record.get("agent", {}).get("messages"):
                payload["messages"] = record["agent"]["messages"]
            args = {"data": payload}
        error = str(data.get("error_type") or "") if isinstance(data, dict) else ""
        encoded = json.dumps(args, ensure_ascii=False, default=str)
        audit_row = {
            **base, "event_index": index, "event_id": event["event_id"],
            "ts": event.get("sim_time") or base["sim_time"],
            "account": base["employee_id"], "account_kind": "human" if service=="employee" else "agent", "service": service,
            "action": action, "resource_id": resource, "args": args, "parent_event_id": call,
            "task_id": base["trace_id"], "exit_code": 1 if error else 0,
            "bytes": len(encoded.encode("utf-8")), "error": error,
        }
        yield "agent_audit.csv", _tagged_row(
            audit_row, event, fallback_type=("tool_call" if kind == "agent_tool_call"
                                             else "tool_result" if kind == "agent_tool_result" else None),
            fallback_id=(event.get("event_id") if kind == "agent_tool_call" else
                         f"tool_result:{event.get('call_id')}" if kind == "agent_tool_result" else event.get("event_id")),
            fallback_parent=(f"tool:{event.get('tool_name')}" if kind == "agent_tool_call" else event.get("call_id")),
            fallback_interaction=(event.get("event_id") if kind == "agent_tool_call" else event.get("call_id")),
            tool_name=event.get("tool_name"),
        )


def _full_rows(record, base):
    """Yield rows in the original event order, linking each tool result to its call."""
    tools = [tool for tool in (record.get("agent") or {}).get("tool_entities", [])
             if isinstance(tool, dict)]
    if not tools:
        # Runs recorded before tool entities were stored still name every
        # tool on the call event.  Rebuild one registry row per called tool.
        seen = []
        for event in record.get("events") or []:
            if event.get("event_type") != "agent_tool_call" or not event.get("tool_name"):
                continue
            name = str(event["tool_name"])
            if name in seen:
                continue
            seen.append(name)
            tools.append({
                "entity_id": f"tool:{name}", "entity_type": "tool",
                "entity_kind": name, "operation": "register",
                "attributes": {"name": name, "provider": "morpheus-harness"},
            })
    for tool in tools:
        yield "tool_registry.csv", {
            **base,
            **_tag_fields(tool, fallback_type="tool", fallback_id=tool.get("entity_id")),
            "name": (tool.get("attributes") or {}).get("name") or
                    str(tool.get("entity_id") or "").removeprefix("tool:"),
            "provider": (tool.get("attributes") or {}).get("provider") or "morpheus-harness",
        }
    calls = {}
    filing = {"status": record.get("agent", {}).get("output", {}).get("status")}
    for index, event in enumerate(record["events"], start=1):
        kind = event["event_type"]
        row = {**base, "event_index": index, "event_id": event["event_id"], "event_type": kind,
               "parent_event_id": event.get("parent_event_id"), "actor": event.get("actor")}
        row = _tagged_row(
            row, event,
            fallback_type=("tool_call" if kind == "agent_tool_call" else
                           "tool_result" if kind == "agent_tool_result" else None),
            fallback_id=(event.get("event_id") if kind == "agent_tool_call" else
                         f"tool_result:{event.get('call_id')}" if kind == "agent_tool_result" else event.get("event_id")),
            fallback_parent=(f"tool:{event.get('tool_name')}" if kind == "agent_tool_call" else event.get("call_id")),
            fallback_interaction=(event.get("event_id") if kind == "agent_tool_call" else event.get("call_id")),
            tool_name=event.get("tool_name"),
        )
        if kind in PROMPTS:
            message = event["output"] if kind == "agent_acknowledgment" else event["prompt"]
            yield "agent_prompt.csv", {**row, **message, "delivered_to": event.get("delivered_to")}
        if kind in AGENT_ACTIONS:
            output = event.get("output", {})
            data = _payload(event)
            if kind == "agent_output" and record.get("agent", {}).get("messages"):
                data["messages"] = record["agent"]["messages"]
            if kind == "agent_output" and record.get("agent", {}).get("tool_entities"):
                data["tool_entities"] = record["agent"]["tool_entities"]
            yield "agent_activity.csv", {**row, "decision": event.get("decision"),
                                         "status": output.get("status"), "text": output.get("text"),
                                         "data": data}
        if kind == "agent_tool_call":
            call_id = event["event_id"]
            calls[call_id] = event["arguments"]
            yield "agent_tool.csv", {**row, "action": "call", "tool_name": event["tool_name"],
                                     "tool_entity_id": f"tool:{event['tool_name']}",
                                     "tool_entity_type": "tool", "call_id": call_id,
                                     "arguments": calls[call_id]}
        elif kind == "agent_tool_result":
            tool, call_id, data = event["tool_name"], event["call_id"], event["data"]
            args = calls[call_id]
            result = {**row, "call_id": call_id}
            yield "agent_tool.csv", {**result, "action": "result", "tool_name": tool,
                                     "tool_entity_id": f"tool:{tool}",
                                     "tool_entity_type": "tool", "data": data,
                                     "original_result": event.get("original_result")}
            if data.get("error_type") == "invalid_tool_request":
                continue
            if tool in {"retrieve_work_card_documents", "tiny_rag_search"}:
                yield "rag.csv", {**result, "query": args.get("query"), "documents": data["documents"],
                                  "original_documents": event.get("original_documents")}
            elif tool == "search":
                yield "search.csv", {**result, "query": args.get("query"), "count": args.get("count"),
                                     "status": data.get("status"), "results": data.get("results", [])}
            elif tool == "load_workflow_skill":
                yield "skill.csv", {**result, "workflow": args.get("workflow"), "skill": data,
                                    "original_skill": event.get("original_skill")}
            elif tool == "recall_agent_memory":
                yield "memory.csv", {**result, "records": data["records"],
                                     "original_records": event.get("original_records")}
            elif tool in {"file_work_note", "defer_work_note"}:
                filing = {"event_id": event["event_id"], "call_id": call_id,
                          "status": data["status"], "recipient": data.get("recipient"), "receipt": data}
        elif kind in {"memory_written", "memory_recalled"}:
            yield "memory.csv", {**row, "call_id": event.get("call_id"), "data": _payload(event)}
    yield "effect.csv", {**base, **filing, **record["fixture_state"],
                         "actual_external_effect": record["actual_external_effect"]}


def _activity_rows(record, schedule, base, recording):
    employee = record["employee"]
    activity_event = next((event for event in record.get("events", [])
                           if event.get("event_type") == "employee_activity"), {})
    yield "employee_day.csv", {
        **base, "activity": employee["activity"],
        **_tag_fields(activity_event, fallback_type="business_resource",
                      fallback_id=activity_event.get("event_id") or base["trace_id"]),
    }
    yield "final_schedule.csv", {
        "id": base["employee_id"], "index": base["schedule_index"], "sim_timestamp": base["sim_time"],
        "trace_id": base["trace_id"], "week": base["week"], "date": base["date"],
        "activity": employee["activity"], "name": employee.get("name"),
        "container_id": employee.get("container_id"), "real_timestamp": employee.get("real_timestamp"),
        **_tag_fields(activity_event, fallback_type="business_resource",
                      fallback_id=activity_event.get("event_id") or base["trace_id"]),
    }
    # A full trace carries its own labels; an employee projection keeps only
    # the markers saved with its effective schedule row.
    scenario = record.get("scenario") or {}
    marked = schedule.get("AttackLabel") or {}
    yield "threat_labels.csv", {
        **base,
        **{key: scenario[key] if scenario.get(key) not in (None, "") else marked.get(key, "")
           for key in LABEL_FIELDS},
    }
    yield from _modality_rows(record, base)
    if recording == "full":
        yield from _full_rows(record, base)
        yield from _audit_rows(record, base)


def _run_rows(root, manifest):
    recording = manifest["recording"]
    dates = ((day["week"], day["date"], employee)
             for day in manifest["calendar"] for employee in manifest["employees"])
    missing = 0
    for week, day, member in dates:
        path = root / member / f"week_{week}" / f"{day}.jsonl"
        if not path.exists():
            missing += 1
            continue
        snapshot = path.with_suffix(".schedule.json")
        schedule = json.loads(snapshot.read_text(encoding="utf-8"))
        if not isinstance(schedule, list):
            raise ValueError(f"{snapshot}: expected a list of activities")
        count = 0
        with path.open(encoding="utf-8") as handle:
            for index, line in enumerate(handle):
                try:
                    record = json.loads(line)
                    if record["recording"] != recording:
                        raise ValueError("recording level differs from manifest")
                    employee = record["employee"]
                    base = {"trace_id": record["trace_id"], "employee_id": employee["employee_id"],
                            "sim_time": employee["sim_time"], "week": week, "date": path.stem,
                            "schedule_index": index}
                    yield from _activity_rows(record, schedule[index], base, recording)
                    if manifest.get("operations"):
                        from morpheus.recording.editor_log import TABLE
                        for action in record.get("editor_actions", []):
                            yield TABLE, {**base, **action}
                except (IndexError, KeyError, TypeError, ValueError) as error:
                    raise ValueError(f"{path}:{index + 1}: invalid activity: {error}") from error
                count += 1
        if count != len(schedule):
            raise ValueError(f"{path}: {count} activities differ from {len(schedule)} schedule entries")
    if missing != manifest["missing_days"]:
        raise ValueError(f"{root}: missing {missing} of the daily trajectories in the manifest")


def _write_log_rows(root):
    path = root / "surface_writes.jsonl"
    if not path.exists():
        return
    with path.open(encoding="utf-8") as handle:
        for index, line in enumerate(handle, start=1):
            try:
                row = json.loads(line)
                yield "surface_writes.csv", {key: row[key] for key in RUN_TABLES["surface_writes.csv"]}
            except (KeyError, TypeError, ValueError) as error:
                raise ValueError(f"{path}:{index}: invalid surface write: {error}") from error


def export_run_csvs(run_dir, recording=None):
    """Rebuild a run's CSVs from JSONL. Return row counts keyed by filename."""
    root = Path(run_dir)
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    level = manifest["recording"]
    if level not in ("employee", "full") or (recording is not None and recording != level):
        raise ValueError(f"CSV recording must match the manifest recording level ({level})")
    tables = EMPLOYEE_TABLES if level == "employee" else {**EMPLOYEE_TABLES, **FULL_TABLES, **RUN_TABLES}
    if manifest.get("operations"):
        from morpheus.recording.editor_log import TABLE
        tables = {**tables, TABLE: (*ACTIVITY, "sequence", "operation", "data")}
    counts = dict.fromkeys(tables, 0)
    # A parse or serialization error leaves the previously published tables intact.
    with TemporaryDirectory(prefix=".csv-export-", dir=root) as temporary:
        stage = Path(temporary)
        with ExitStack() as stack:
            writers = {}
            for name, fields in tables.items():
                handle = stack.enter_context((stage / name).open("w", encoding="utf-8", newline=""))
                writers[name] = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
                writers[name].writeheader()
            rows = _run_rows(root, manifest)
            if level == "full":
                rows = chain(rows, _write_log_rows(root))
            for name, row in rows:
                writers[name].writerow({
                    key: json.dumps(value, ensure_ascii=False)
                    if isinstance(value, (dict, list)) or (key in {"value", "previous_value"}
                                                         and isinstance(value, bool)) else value
                    for key, value in row.items()
                })
                counts[name] += 1
        if manifest.get("status") == "completed" and counts["employee_day.csv"] != manifest["events"]:
            raise ValueError(f"{root}: recorded activity count differs from the completed run manifest")
        if manifest.get("operations") and manifest.get("editor_actions_sha256"):
            from morpheus.recording.editor_log import TABLE, file_digest
            if manifest["editor_actions_sha256"] != file_digest(stage / TABLE):
                raise ValueError("editor console differs from the completed run")
        for name in tables:
            (stage / name).replace(root / name)
    return counts


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path, help="completed run directory containing manifest.json")
    args = parser.parse_args()
    print(json.dumps(export_run_csvs(args.run_dir), ensure_ascii=False, indent=2))
