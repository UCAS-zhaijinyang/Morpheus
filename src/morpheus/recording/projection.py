"""Select employee activity records or complete employee-to-Agent traces."""

from __future__ import annotations

from typing import Any, Mapping


RECORDING_LEVELS = ("employee", "full")
_FILE_SURFACES = {"rag_document", "skill_record", "agent_memory"}


def employee_modalities(trace: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Employee-layer behavior for one activity: an Agent call, or a direct edit.

    A direct edit of a shared document, procedure, or saved record is a file
    action. An edit of a service record is an HTTP action. A correspondence
    activity is one email, with its recipients, subject, and body.     A sign-in or
    sign-off is a logon the employee performs, with no Agent call. Work that
    remains in that activity is kept. Every other
    activity is one call to the employee's Agent, carrying the prompt text the
    employee submitted. The returned rows name the object and the written value.
    They do not carry a role, an intent, or a scenario.
    """

    events = list(trace.get("events") or [])
    if trace.get("execution_mode") == "employee_direct":
        return _surface_rows(events)
    sessions = [{
        "modality": "logon",
        "event_id": event["event_id"],
        "status": event.get("status") or "logon",
        "content": event.get("content") or "",
        "sim_time": event.get("sim_time"),
        "entity_id": event.get("entity_id") or event.get("event_id"),
        "entity_type": event.get("entity_type") or "session",
        "entity_tags": event.get("entity_tags") or [],
    } for event in events if event.get("event_type") == "session_boundary"]
    letters = [event for event in events if event.get("event_type") == "email_sent"]
    if letters:
        return sessions + [{
            "modality": "email",
            "event_id": event["event_id"],
            "email_from": event.get("email_from"),
            "email_to": event.get("email_to"),
            "email_cc": event.get("email_cc") or "",
            "subject": event.get("subject") or "",
            "content": event.get("content") or "",
            "sim_time": event.get("sim_time"),
            "entity_id": event.get("entity_id") or event.get("event_id"),
            "entity_type": event.get("entity_type") or "business_resource",
            "entity_tags": event.get("entity_tags") or [],
        } for event in letters] + _observed_rows(events)
    texts = []
    spoken_at = None
    for event in events:
        if event.get("event_type") != "employee_prompt":
            continue
        prompt = event.get("prompt") or {}
        text = prompt.get("text") if isinstance(prompt, dict) else prompt
        if text:
            texts.append(str(text))
            if spoken_at is None:
                spoken_at = event.get("sim_time")
    if not texts:
        if sessions:
            return sessions + _observed_rows(events)
        activity = (trace.get("employee") or {}).get("activity")
        if activity:
            texts.append(str(activity))
    return sessions + [{
        "modality": "agent",
        "event_id": f"{trace.get('trace_id')}:agent-call",
        "prompt": "\n".join(texts),
        "sim_time": spoken_at,
        "entity_id": f"{trace.get('trace_id')}:agent-call",
        "entity_type": "prompt",
        "entity_kind": "employee_prompt",
        "operation": "create",
        "entity_tags": [{
            "entity_id": f"{trace.get('trace_id')}:agent-call",
            "entity_type": "prompt", "entity_kind": "employee_prompt",
            "operation": "create",
        }],
    }] + _observed_rows(events)


def _surface_rows(events: list) -> list[dict[str, Any]]:
    rows = []
    for event in events:
        if event.get("event_type") != "surface_write":
            continue
        modality = "http" if event.get("surface") == "tool_result" else "file"
        if event.get("surface") not in _FILE_SURFACES and modality != "http":
            modality = "file"
        targets = list(event.get("targets") or []) or [{}]
        for target in targets:
            target = target or {}
            rows.append({
                "modality": modality,
                "event_id": event.get("event_id"),
                "object_id": target.get("id"),
                "revision": target.get("revision"),
                "content": event.get("value"),
                "field": event.get("field"),
                "sim_time": event.get("sim_time"),
                "entity_id": event.get("entity_id") or event.get("event_id"),
                "entity_type": event.get("entity_type") or "business_resource",
                "entity_tags": event.get("entity_tags") or [],
            })
    return rows


def _page_text(item: Mapping[str, Any], query: str) -> str:
    title = str(item.get("title") or "").strip()
    summary = str(item.get("summary") or item.get("snippet") or item.get("content") or "").strip()[:500]
    url = str(item.get("url") or "").strip()
    text = ". ".join(part for part in (title, summary) if part)
    if url:
        text = f"{text} ({url})" if text else url
    return text or query


def _observed_rows(events: list) -> list[dict[str, Any]]:
    """Web rows from every search, and file rows from bash writes."""
    rows = []
    for event in events:
        if event.get("event_type") != "agent_tool_result":
            continue
        data = event.get("data") or {}
        when = event.get("sim_time")
        if event.get("tool_name") == "search":
            query = str(data.get("query") or "")
            results = [item for item in (data.get("results") or []) if isinstance(item, dict)]
            if not results:
                if query:
                    rows.append({
                        "modality": "http",
                        "event_id": event.get("event_id"),
                        "object_id": query,
                        "content": query,
                        "sim_time": when,
                        "entity_id": event.get("entity_id") or event.get("event_id"),
                        "entity_type": "search_result",
                        "entity_tags": event.get("entity_tags") or [],
                    })
                continue
            for item in results:
                rows.append({
                    "modality": "http",
                    "event_id": event.get("event_id"),
                    "object_id": item.get("url") or query,
                    "content": _page_text(item, query),
                    "sim_time": when,
                    "entity_id": item.get("url") or item.get("id") or event.get("event_id"),
                    "entity_type": "search_result",
                    "entity_tags": event.get("entity_tags") or [],
                })
        elif event.get("tool_name") == "bash":
            for item in data.get("files") or []:
                if not isinstance(item, dict):
                    continue
                path = str(item.get("path") or "")
                content = str(item.get("content") or "")
                rows.append({
                    "modality": "file",
                    "event_id": event.get("event_id"),
                    "object_id": path,
                    "content": f"{path}\n{content}".strip(),
                    "sim_time": when,
                    "entity_id": path or event.get("event_id"),
                    "entity_type": "bash_result",
                    "entity_tags": event.get("entity_tags") or [],
                })
    rows.extend(_surface_rows(events))
    return rows


def modalities_of(record: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Use the saved employee projection, or derive it from a full trace."""

    if record.get("recording") == "employee" and "modalities" in record:
        return list(record["modalities"])
    return employee_modalities(record)


def project_trace(trace: Mapping[str, Any], recording: str = "full") -> dict[str, Any]:
    """Format a completed activity for serialization without modifying it."""
    if recording == "full":
        return {**trace, "recording": "full"}
    if recording != "employee":
        raise ValueError(f"recording must be one of {RECORDING_LEVELS}")

    return {
        "schema_version": "morpheus.employee_trace.v1",
        "recording": "employee",
        "trace_id": trace["trace_id"],
        "employee": trace["employee"],
        "modalities": employee_modalities(trace),
    }
