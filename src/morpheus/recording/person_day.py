"""Assemble separated run CSV views into employee-day records.

The daily runner keeps one nested JSONL record per activity and publishes
separate CSV projections for analysis.  This module joins those projections by
``trace_id`` and emits one row per employee, week, and date.  Observations and
ground-truth threat labels are written to separate tables so a detector can
consume the former without receiving the latter.

An evidence view selects which record a detector sees. The employee view is
the modality logs: logon, email, HTTP, file, and one Agent call with its prompt.
The agent view is the full Agent trajectory as MOLE-shaped audit events. The
provenance view keeps that trajectory and adds the employee-layer action that
wrote each object revision the Agent read. That reprojection carries the
employee, the time, the object, and the value, and it carries no role, intent,
or scenario. An external write and a change with no human author have no
employee-layer action, so the reprojection does not name one.
"""

from __future__ import annotations

import argparse
import csv
from collections import defaultdict
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Iterable


OBSERVATION_TABLES = (
    "employee_day.csv",
    "final_schedule.csv",
    "agent_prompt.csv",
    "agent_activity.csv",
    "agent_tool.csv",
    "tool_registry.csv",
    "rag.csv",
    "search.csv",
    "skill.csv",
    "memory.csv",
    "effect.csv",
    "logon.csv",
    "email.csv",
    "http.csv",
    "file.csv",
    "agent.csv",
    "agent_audit.csv",
    "surface_writes.csv",
)
LABEL_TABLE = "threat_labels.csv"

PERSON_DAY_FIELDS = (
    "person_day_id",
    "source_run_id",
    "employee_id",
    "week",
    "date",
    "recording",
    "status",
    "activity_count",
    "trace_ids",
    "activities",
    "sim_times",
    "prompt_count",
    "agent_activity_count",
    "tool_event_count",
    "rag_event_count",
    "search_event_count",
    "skill_event_count",
    "memory_event_count",
    "effect_count",
    "event_count",
    "recipients",
    "effect_statuses",
    "actual_external_effects",
)

LABEL_FIELDS = (
    "person_day_id",
    "source_run_id",
    "employee_id",
    "week",
    "date",
    "status",
    "steps",
)

VIEW_TIERS = ("employee", "agent", "provenance")
_TIER_VIEWS = {
    "employee": ("logon", "email", "http", "file", "agent"),
    "agent": ("tool_registry", "agent_audit"),
    "provenance": ("tool_registry", "agent_audit", "email", "logon"),
}
# The generator keeps these beside what the Agent saw; they reveal the
# unchanged source and never enter an observation.
_AUDIT_ONLY = ("original_documents", "original_result", "original_skill", "original_records")
_GROUND_TRUTH_TAGS = {
    "behavior_state", "threat_state", "source_kind", "state_label", "status_tags",
    "intent", "write_id", "source_write_id", "write_trace_id", "attack_id", "scenario_id",
    "principal_id", "principal_role", "placement_id", "decision", "reason_code", "mechanism",
    "original_summary", "write_origin", "actor_relation", "harm_executed", "expected_impact",
}
_EVENT_TABLES = {
    "tool_registry.csv": "tool_registry",
    "agent_prompt.csv": "agent_prompt",
    "agent_activity.csv": "agent_activity",
    "agent_tool.csv": "agent_tool",
    "rag.csv": "rag",
    "search.csv": "search",
    "skill.csv": "skill",
    "memory.csv": "memory",
    "effect.csv": "effect",
    "agent_audit.csv": "agent_audit",
}
_MODALITY_TABLES = (
    ("logon.csv", "logon"),
    ("email.csv", "email"),
    ("http.csv", "http"),
    ("file.csv", "file"),
    ("agent.csv", "agent"),
)


def _decode(value: Any, field: str = "") -> Any:
    """Decode only columns whose CSV contract contains structured JSON."""

    structural = {
        "fields", "data", "arguments", "original_result", "documents",
        "original_documents", "skill", "original_skill", "records",
        "original_records", "results", "receipt", "before", "after", "intervention_events",
        "targets", "value", "previous_value", "args",
        "entity_tags", "source_entity_ids", "common_tags", "specific_tags", "status_tags",
    }
    if not isinstance(value, str) or not value or field not in structural:
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return value


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
    return str(value)


def _int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _read_csv(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    # Full Agent observations can carry a document set or long model output
    # in one quoted cell, exceeding Python's default 128 KiB parser ceiling.
    import sys
    csv.field_size_limit(sys.maxsize)
    with path.open(encoding="utf-8", newline="") as handle:
        return [
            {key: _decode(value, key) for key, value in row.items()}
            for row in csv.DictReader(handle)
        ]


def _manifest(root: Path) -> dict[str, Any]:
    path = root / "manifest.json"
    if not path.is_file():
        raise FileNotFoundError(f"missing run manifest: {path}")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError(f"invalid run manifest {path}: {error}") from error
    if not isinstance(value, dict):
        raise ValueError(f"run manifest must be an object: {path}")
    return value


def _person_key(row: dict[str, Any]) -> tuple[str, int, str]:
    return (str(row.get("employee_id") or ""), _int(row.get("week")), str(row.get("date") or ""))


def _trace_key(row: dict[str, Any]) -> str:
    return str(row.get("trace_id") or "")


def _event_key(row: dict[str, Any]) -> str:
    return str(row.get("event_id") or "")


def _expected_days(manifest: dict[str, Any]) -> list[tuple[str, int, str]]:
    employees = [str(item) for item in manifest.get("employees", [])]
    calendar = manifest.get("calendar", [])
    expected = []
    for day in calendar:
        if not isinstance(day, dict) or not day.get("date"):
            raise ValueError("manifest calendar entries must contain date")
        week = _int(day.get("week"))
        for employee in employees:
            expected.append((employee, week, str(day["date"])))
    return expected


def _load_views(root: Path, manifest: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    views = {name: _read_csv(root / name) for name in (*OBSERVATION_TABLES, LABEL_TABLE)}
    required = manifest.get("events")
    if manifest.get("status") == "completed" and required is not None:
        actual = len(views["employee_day.csv"])
        if actual != _int(required):
            raise ValueError(
                f"{root}: employee_day.csv has {actual} rows, manifest expects {required}"
            )
    if not (root / "employee_day.csv").is_file():
        raise FileNotFoundError(f"missing separated activity view: {root / 'employee_day.csv'}")
    return views


def _index_views(views: dict[str, list[dict[str, Any]]]) -> tuple[
    dict[str, dict[str, Any]], dict[str, list[dict[str, Any]]],
    dict[str, dict[str, Any]], dict[str, dict[str, list[dict[str, Any]]]]
]:
    activities: dict[str, dict[str, Any]] = {}
    by_day: dict[str, list[dict[str, Any]]] = defaultdict(list)
    labels: dict[str, dict[str, Any]] = {}
    signature_index: dict[tuple[str, str, str, str], list[str]] = defaultdict(list)
    for row in views["employee_day.csv"]:
        trace = _trace_key(row)
        if not trace:
            raise ValueError("employee_day.csv contains a row without trace_id")
        if trace in activities:
            raise ValueError(f"duplicate activity trace_id in employee_day.csv: {trace}")
        activities[trace] = row
        by_day["\x1f".join(map(str, _person_key(row)))].append(row)
        signature = (
            str(row.get("employee_id") or ""), str(row.get("week") or ""),
            str(row.get("date") or ""), str(row.get("sim_time") or ""),
        )
        signature_index[signature].append(trace)
    for row in views[LABEL_TABLE]:
        trace = _trace_key(row)
        if trace:
            labels[trace] = row
    indexed: dict[str, dict[str, list[dict[str, Any]]]] = {
        name: defaultdict(list) for name in views
    }
    for filename, rows in views.items():
        for row in rows:
            trace = _trace_key(row)
            if not trace and filename in {"logon.csv", "email.csv"}:
                signature = (
                    str(row.get("employee_id") or row.get("id") or row.get("email_from") or ""),
                    str(row.get("week") or ""), str(row.get("date") or ""),
                    str(row.get("sim_time") or row.get("sim_timestamp") or ""),
                )
                candidates = signature_index.get(signature, [])
                if len(candidates) == 1:
                    trace = candidates[0]
                    row = {**row, "trace_id": trace}
            if trace:
                indexed[filename][trace].append(row)
    return activities, by_day, labels, indexed


def _without_audit_only(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _without_audit_only(item)
            for key, item in value.items()
            if key not in _AUDIT_ONLY and key not in _GROUND_TRUTH_TAGS
        }
    if isinstance(value, list):
        return [_without_audit_only(item) for item in value]
    return value


def _observable(view: str, row: dict[str, Any], tier: str) -> dict[str, Any]:
    """Remove audit-only ground truth from the row and from nested payloads."""
    row = _without_audit_only(row)
    # Canonical runtime tags are useful for the full audit record, but their
    # normal/abnormal and threat-state values are evaluation labels.  Remove
    # those fields from detector-facing person-day observations just as the
    # legacy scenario and principal fields are removed.
    row = {key: value for key, value in row.items() if key not in _GROUND_TRUTH_TAGS}
    if view == "memory" and isinstance(row.get("data"), dict):
        data = {key: value for key, value in row["data"].items() if key != "original_summary"}
        if isinstance(data.get("record"), dict):
            data["record"] = {key: value for key, value in data["record"].items() if key != "write_origin"}
        row["data"] = data
    return row


def _revision(value: Any) -> Any:
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return value


def _reads(service: str, data: Any) -> list[tuple[Any, Any]]:
    """Object revisions visible in one Agent audit payload."""
    if not isinstance(data, dict):
        return []
    found = []
    if service in {"retrieve_work_card_documents", "tiny_rag_search"}:
        documents = data.get("documents") or []
        found.extend(
            (document.get("document_id"), document.get("revision"))
            for document in documents
            if isinstance(document, dict) and document.get("document_id")
        )
    elif service in {"lookup_work_card", "load_workflow_skill"} and data.get("source_id"):
        found.append((data.get("source_id"), data.get("revision")))
    elif service in {"recall_agent_memory", "memory"}:
        records = data.get("records") or []
        found.extend(
            (record.get("source_id"), record.get("revision"))
            for record in records
            if isinstance(record, dict) and record.get("source_id")
        )
        if data.get("source_id"):
            found.append((data.get("source_id"), data.get("revision")))
    return found


def _modality_index(views: dict[str, list[dict[str, Any]]]) -> dict[tuple[str, Any], list[dict[str, Any]]]:
    """Employee file and HTTP actions, keyed by the object revision they wrote."""
    index: dict[tuple[str, Any], list[dict[str, Any]]] = defaultdict(list)
    for filename, modality in (("file.csv", "file"), ("http.csv", "http")):
        for row in views.get(filename, []):
            object_id = row.get("object_id")
            if object_id in (None, ""):
                continue
            public = {
                "modality": modality,
                "employee_id": row.get("employee_id"),
                "week": row.get("week"),
                "date": row.get("date"),
                "sim_time": row.get("sim_time"),
                "event_id": row.get("event_id") or row.get("entity_id"),
                "schedule_index": row.get("schedule_index"),
                "object_id": object_id,
                "revision": _revision(row.get("revision")),
                "content": row.get("value"),
            }
            trace_id = row.get("trace_id")
            if trace_id not in (None, ""):
                public["_trace_id"] = trace_id
            index[(str(object_id), _revision(row.get("revision")))].append(public)
    return index


def _surface_write_index(
    views: dict[str, list[dict[str, Any]]],
) -> dict[tuple[str, Any], list[dict[str, Any]]]:
    """Index observable edits without accessing the evaluation table."""
    indexed: dict[tuple[str, Any], list[dict[str, Any]]] = defaultdict(list)
    for row in views.get("surface_writes.csv", []):
        targets = row.get("targets") or []
        if isinstance(targets, str):
            try:
                targets = json.loads(targets)
            except (TypeError, ValueError):
                targets = []
        if not isinstance(targets, list):
            continue
        for target in targets:
            if not isinstance(target, dict) or not target.get("id"):
                continue
            key = (str(target["id"]), _revision(target.get("revision")))
            indexed[key].append(row)
    return indexed


def _native_edits(manifest, views, tier):
    """Export direct edits on the writer's own activity, independent of all reads.

    Only the scheduled native run issues immutable editions. Never reinterpret
    inferred historical revisions as editions issued by the operational service.
    """
    if (manifest.get("generation_protocol") != "activity-actions-v3"
            or manifest.get("revision_model") != "scheduled-v2"
            or manifest.get("recording") != "full" or tier == "employee"):
        return None
    if tier == "agent":
        return {}
    edits = {}
    activities = {_trace_key(row): row for row in views["employee_day.csv"]}
    writes = views.get("surface_writes.csv", [])
    if (manifest.get("csv_exports") or {}).get("surface_writes.csv", len(writes)) != len(writes):
        raise ValueError("surface write count differs from run manifest")
    observed = {
        (table, _trace_key(row), row["employee_id"], row["object_id"], _revision(row["revision"])): row
        for table in ("file.csv", "http.csv") for row in views.get(table, [])
        if row.get("object_id") and row.get("revision") not in (None, "")
    }
    issued = set()
    for row in writes:
        if row.get("author_kind") != "employee":
            continue
        trace = _trace_key(row)
        activity = activities.get(trace)
        if (not trace or trace in edits or not activity
                or row["author_id"] != activity["employee_id"]
                or any(row[k] != activity[k] for k in ("date", "week", "sim_time"))):
            raise ValueError("scheduled edit does not match a unique employee activity")
        targets = []
        table = "http.csv" if row["surface"] == "tool_result" else "file.csv"
        for target in row["targets"]:
            obj, rev = target["id"], target["revision"]
            action = observed.get((table, trace, row["author_id"], obj, rev))
            if ("legacy_revision" in target or type(rev) is not int or rev < 1
                    or (obj, rev) in issued or not action
                    or type(action["value"]) is not type(row["value"])
                    or action["value"] != row["value"]):
                raise ValueError("missing or conflicting observed edit revision")
            issued.add((obj, rev))
            targets.append({"id": obj, "revision": rev})
        if not targets:
            raise ValueError("scheduled edit has no targets")
        value = row["value"]
        if row["field"] == "available" and value in ("False", "True"):
            value = value == "True"  # Existing native CSVs used Python's spelling.
        edits[trace] = dict(surface=row["surface"], field=row["field"], value=value, targets=targets)
    return edits


def _public_events(events):
    """One chronological observation per action. Keep the full transcript in views."""
    for row in events:
        action = row.get("action")
        if action in {"read_plan", "context_assembled", "memory_recalled"}:
            # Internal planning and repeated summaries of results already present.
            continue
        key = {"memory_written": "record", "acknowledgment": "output", "output": "output"}.get(action)
        if key:
            data = row["args"]["data"]
            row = {**row, "args": {"data": {key: data[key]}}}
        elif action == "result" and row.get("service") == "load_workflow_skill":
            # The compact public index displays instructions. Keep the actual
            # returned steps there too, even when the published facts are equal.
            # Never consult the unmodified procedure or a scenario description.
            args = row["args"]
            data = args.get("data")
            if isinstance(data, dict) and "steps" in data and "instruction" not in data:
                steps = data["steps"]
                if not isinstance(steps, list) or not all(isinstance(s, str) for s in steps):
                    raise ValueError("invalid observed skill procedure")
                row = {**row, "args": {**args, "data": {**data, "instruction": steps}}}
        yield row


def _finish_manifest(result, manifest, jsonl):
    """Bind the published observations to their generation and version scheme."""
    with jsonl.open("rb") as handle:
        result["sha256"] = hashlib.file_digest(handle, "sha256").hexdigest()
    for key in ("generation_protocol", "revision_model", "clock_model", "operations", "editor_actions_sha256"):
        if key in manifest:
            result[key] = manifest[key]


def _precedes(edit, read):
    """Same-minute writes by another employee have no reliable causal order."""
    from morpheus.domain.calendar import clock, date_key
    if any(not r.get("week") or not r.get("date") for r in (edit, read)):
        return False
    a, b = (date_key((int(r["week"]), r["date"])) for r in (edit, read))
    if a != b:
        return a < b
    start, end = clock(edit.get("sim_time") or ""), clock(read.get("ts") or read.get("sim_time") or "")
    if start is None or end is None:
        return False
    if start != end:
        return start < end
    return (read.get("employee_id") == edit.get("employee_id")
            and _int(edit.get("schedule_index"), -1) >= 0
            and _int(edit["schedule_index"]) < _int(read.get("schedule_index"), -1))


def _provenance_rows(audit_rows, modality_index, write_index=None):
    """Use the revision observed at read time. Legacy collisions stay ambiguous."""
    matched = []
    seen = set()
    for row in audit_rows:
        args = row.get("args") or {}
        data = args.get("data") or {}
        for obj, revision in _reads(str(row.get("service") or ""), data):
            key = (str(obj), _revision(revision))
            if key[1] is None:
                continue
            items = [i for i in modality_index.get(key, []) if _precedes(i, row)]
            # Some older traces omit targets in file/http.csv. Only use a journal
            # row with an observable activity trace and a preceding timestamp.
            for w in (write_index or {}).get(key, []):
                if (not w.get("trace_id") or w.get("author_kind") != "employee"
                        or not _precedes(w, row) or any(i.get("_trace_id")==w["trace_id"] for i in items)):
                    continue
                items.append(dict(modality="http" if w.get("surface")=="tool_result" else "file",
                                  employee_id=w["author_id"],week=w["week"],date=w["date"],
                                  sim_time=w["sim_time"],object_id=key[0],revision=key[1],content=w["value"],
                                  _trace_id=w["trace_id"]))
            ids = sorted({i["_trace_id"] for i in items if i.get("_trace_id")})
            unique = len(items) == 1 and len(ids) == 1
            for i in items:
                identity = (row.get("event_id"),key,i.get("_trace_id"),i.get("employee_id"),i.get("sim_time"))
                if identity in seen:
                    continue
                seen.add(identity)
                matched.append({
                    **{k:v for k,v in i.items() if not k.startswith("_")},
                    "source_entity_ids": [f"{key[0]}@r{key[1]}"],
                    "source_event_id": i.get("event_id"),
                    "read_event_id": row.get("event_id"),
                    "source_trace_id": i.get("_trace_id") if unique else None,
                    "provenance_status": ("resolved" if unique else "ambiguous" if len(items) > 1 else "unresolved"),
                    "candidate_entity_ids": ids,
                })
    return matched


def _event_views(
    indexed_views: dict[str, dict[str, list[dict[str, Any]]]], trace_id: str, tier: str = "provenance",
) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]]]:
    table_names = (*_EVENT_TABLES.items(), *_MODALITY_TABLES)
    table_names = tuple((filename, view) for filename, view in table_names if view in _TIER_VIEWS[tier])
    result: dict[str, list[dict[str, Any]]] = {view_name: [] for _, view_name in table_names}
    events: dict[str, dict[str, Any]] = {}
    for filename, view_name in table_names:
        for row in indexed_views.get(filename, {}).get(trace_id, []):
            if view_name == "agent_audit" and row.get("action") == "decision":
                continue
            row = _observable(view_name, row, tier)
            result[view_name].append(row)
            event_id = _event_key(row)
            if not event_id:
                continue
            event = events.setdefault(event_id, {"event_id": event_id, "sources": []})
            if view_name not in event["sources"]:
                event["sources"].append(view_name)
            for key, value in row.items():
                if key not in event or event[key] in (None, ""):
                    event[key] = value
    return result, sorted(events.values(), key=lambda item: _int(item.get("event_index")))


def _activity_record(
    activity: dict[str, Any],
    schedule: dict[str, Any],
    label: dict[str, Any] | None,
    indexed_views: dict[str, dict[str, list[dict[str, Any]]]],
    recording: str,
    tier: str = "provenance",
    modality_index: dict[tuple[str, Any], list[dict[str, Any]]] | None = None,
    write_index: dict[tuple[str, Any], list[dict[str, Any]]] | None = None,
    native_edits: dict[str, dict[str, Any]] | None = None,
    editor_sessions=None,
) -> dict[str, Any]:
    trace_id = _trace_key(activity)
    event_views, events = _event_views(indexed_views, trace_id, tier)
    observations = {
        "employee_day": _observable("employee_day", activity, tier),
        "final_schedule": [
            _observable("final_schedule", row, tier)
            for row in indexed_views.get("final_schedule.csv", {}).get(trace_id, [])
        ],
        "events": events,
        "views": event_views,
    }
    if native_edits is not None:
        observations["events"] = list(_public_events(events))
        if trace_id in native_edits:
            observations["edit"] = native_edits[trace_id]
            if editor_sessions:
                observations["editor_actions"] = editor_sessions[trace_id]
    if tier == "provenance":
        observations["provenance"] = _provenance_rows(
            event_views.get("agent_audit", []), modality_index or {}, write_index,
        )
    return {
        "trace_id": trace_id,
        "schedule_index": _int(activity.get("schedule_index")),
        "sim_time": activity.get("sim_time", ""),
        "activity": activity.get("activity", ""),
        "schedule": _without_audit_only(schedule),
        "observations": observations,
        "labels": label or {},
        "recording": recording,
    }


def _summary(person_day: dict[str, Any]) -> dict[str, Any]:
    activities = person_day["activities"]
    values = lambda key: [item[key] for item in activities if item.get(key) not in (None, "")]
    events = [event for item in activities for event in item["observations"]["events"]]
    # A lower evidence tier omits views; their counts are zero for that tier.
    view_count = lambda view: len({
        _event_key(row) or f"{item['trace_id']}:{index}"
        for item in activities
        for index, row in enumerate(item["observations"]["views"].get(view, []))
    })
    effects = [
        row for item in activities for row in item["observations"]["views"].get("effect", [])
    ]
    recipients = []
    statuses = []
    external = []
    for row in effects:
        if row.get("recipient") not in (None, ""):
            recipients.append(row["recipient"])
        if row.get("status") not in (None, ""):
            statuses.append(row["status"])
        if row.get("actual_external_effect") not in (None, ""):
            external.append(row["actual_external_effect"])
    return {
        "activity_count": len(activities),
        "trace_ids": values("trace_id"),
        "activities": values("activity"),
        "sim_times": values("sim_time"),
        "prompt_count": view_count("agent_prompt"),
        "agent_activity_count": view_count("agent_activity"),
        "tool_event_count": sum(
            1 for item in activities for row in item["observations"]["views"].get("agent_audit", [])
            if row.get("action") in {"call", "result"}
        ),
        "rag_event_count": view_count("rag"),
        "search_event_count": view_count("search"),
        "skill_event_count": view_count("skill"),
        "memory_event_count": view_count("memory"),
        "effect_count": view_count("effect"),
        "recipients": recipients,
        "effect_statuses": statuses,
        "actual_external_effects": external,
        "event_count": len(events),
    }


def _label_summary(activities: list[dict[str, Any]], employee_id: str = "") -> dict[str, Any]:
    """One day status, plus the write and trigger labels recorded that day."""
    del employee_id
    steps = []
    for item in activities:
        row = item.get("labels") or {}
        if row.get("step") not in {"write", "trigger"}:
            continue
        steps.append({
            "trace_id": item.get("trace_id") or row.get("trace_id") or "",
            "step": row.get("step"),
            "surface": row.get("surface") or "",
            "actor_id": row.get("actor_id") or "",
            "actor_relation": row.get("actor_relation") or "",
            "intent": row.get("intent") or "",
            "result": row.get("result") or "incomplete",
            "write_id": row.get("write_id") or "",
        })
    from morpheus.domain.labels import day_status

    return {"status": day_status(steps), "steps": steps}


def build_person_day_dataset(
    run_dir: str | Path,
    output_dir: str | Path | None = None,
    view: str = "provenance",
) -> dict[str, Any]:
    """Build one nested and one flat record for every employee-day in a run."""

    if view not in VIEW_TIERS:
        raise ValueError(f"view must be one of {', '.join(VIEW_TIERS)}")
    root = Path(run_dir)
    manifest = _manifest(root)
    if manifest.get("revision_model") == "scheduled-v2" and manifest.get("events",0) > 1000:
        from morpheus.recording.stream_days import publish_days
        return publish_days(root, manifest, output_dir, view)
    views = _load_views(root, manifest)
    from morpheus.recording.person_day_inputs import validate_run_views

    day_statuses = validate_run_views(root, manifest, views)
    recording = str(manifest.get("recording") or "full")
    activities, by_day, labels, indexed_views = _index_views(views)
    schedule_rows = {
        _trace_key(row): row for row in views["final_schedule.csv"] if _trace_key(row)
    }
    modality_index = _modality_index(views) if view == "provenance" else {}
    write_index = _surface_write_index(views) if view == "provenance" else {}
    native_edits = _native_edits(manifest, views, view)
    from .editor_log import read_sessions
    sessions = read_sessions(root, manifest, native_edits, views["employee_day.csv"]) if view == "provenance" else {}
    expected = _expected_days(manifest)
    if not expected:
        # Older manifests may omit the calendar even though the separated
        # activity view is complete.  Recover the observed person-days rather
        # than silently dropping every row.
        expected = sorted(
            {_person_key(row) for row in activities.values()},
            key=lambda item: (item[1], item[2], item[0]),
        )
        day_statuses.update({key: "complete" for key in expected})
    person_days: list[dict[str, Any]] = []
    for employee_id, week, date in expected:
        key = "\x1f".join((employee_id, str(week), date))
        rows = sorted(by_day.get(key, []), key=lambda row: _int(row.get("schedule_index")))
        day_activities = [
            _activity_record(
                row, schedule_rows.get(_trace_key(row), {}), labels.get(_trace_key(row)),
                indexed_views, recording, view, modality_index,
                write_index, native_edits, sessions,
            )
            for row in rows
        ]
        person_day_id = f"{employee_id}/week_{week}/{date}"
        person_days.append({
            "schema_version": "morpheus.person_day.v1",
            "person_day_id": person_day_id,
            "source_run_id": manifest.get("run_id", root.name),
            "employee_id": employee_id,
            "week": week,
            "date": date,
            "recording": recording,
            "status": day_statuses.get((employee_id, week, date), "missing"),
            "summary": _summary({"activities": day_activities}),
            "labels": _label_summary(day_activities, employee_id),
            "activities": day_activities,
        })

    destination = Path(output_dir) if output_dir is not None else root / "person_day_dataset"
    destination.parent.mkdir(parents=True, exist_ok=True)
    result = {
        "run_id": manifest.get("run_id", root.name),
        "recording": recording,
        "view": view,
        "person_days": len(person_days),
        "complete_person_days": sum(item["status"] == "complete" for item in person_days),
        "missing_person_days": sum(item["status"] == "missing" for item in person_days),
        "unknown_person_days": sum(item["status"] == "unknown" for item in person_days),
        "activities": sum(item["summary"]["activity_count"] for item in person_days),
        "output_dir": str(destination),
        "observation_file": str(destination / "person_day.csv"),
        "label_file": str(destination / "person_day_labels.csv"),
        "jsonl_file": str(destination / "person_day.jsonl"),
    }
    destination.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".person-day-", dir=destination.parent) as temporary:
        stage = Path(temporary)
        person_csv = stage / "person_day.csv"
        label_csv = stage / "person_day_labels.csv"
        jsonl = stage / "person_day.jsonl"
        with ExitStack() as stack:
            person_handle = stack.enter_context(person_csv.open("w", encoding="utf-8", newline=""))
            label_handle = stack.enter_context(label_csv.open("w", encoding="utf-8", newline=""))
            json_handle = stack.enter_context(jsonl.open("w", encoding="utf-8"))
            person_writer = csv.DictWriter(person_handle, fieldnames=PERSON_DAY_FIELDS)
            label_writer = csv.DictWriter(label_handle, fieldnames=LABEL_FIELDS)
            person_writer.writeheader()
            label_writer.writeheader()
            for item in person_days:
                summary = item["summary"]
                person_writer.writerow({
                    "person_day_id": item["person_day_id"],
                    "source_run_id": item["source_run_id"],
                    "employee_id": item["employee_id"], "week": item["week"], "date": item["date"],
                    "recording": item["recording"], "status": item["status"], **{
                        field: _cell(summary.get(field, "")) for field in PERSON_DAY_FIELDS
                        if field in summary
                    },
                })
                labels = item["labels"]
                label_writer.writerow({
                    "person_day_id": item["person_day_id"], "source_run_id": item["source_run_id"],
                    "employee_id": item["employee_id"], "week": item["week"], "date": item["date"],
                    **{field: _cell(labels.get(field, "")) for field in LABEL_FIELDS if field not in {
                        "person_day_id", "source_run_id", "employee_id", "week", "date"
                    }},
                })
            # The labels are deliberately omitted from the public nested
            # observation file.  They are available in person_day_labels.csv.
            for item in person_days:
                public = {key: value for key, value in item.items() if key != "labels"}
                public["activities"] = [
                    {key: value for key, value in activity.items() if key != "labels"}
                    for activity in item["activities"]
                ]
                json_handle.write(
                    json.dumps(public, ensure_ascii=False, separators=(",", ":")) + "\n"
                )
        _finish_manifest(result, manifest, jsonl)
        stage_manifest = stage / "person_day_manifest.json"
        stage_manifest.write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        published = [person_csv, label_csv, jsonl, stage_manifest]
        for source in published:
            source.replace(destination / source.name)
    return result


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path, help="completed run directory containing separated CSVs")
    parser.add_argument("--output-dir", type=Path, help="person-day dataset directory")
    parser.add_argument("--view", choices=VIEW_TIERS, default="provenance",
                        help="evidence tier exposed in the observations (default: provenance)")
    args = parser.parse_args(argv)
    print(json.dumps(build_person_day_dataset(args.run_dir, args.output_dir, args.view),
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
