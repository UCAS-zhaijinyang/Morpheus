"""Check one proposed source using only public events and already delivered history.

A supported source identifies a writer or explicit requester for an applied
field. It does not establish intent, authorization or incident severity. This
module neither retrieves more evidence nor selects, ranks or scores employees.
"""

import re

from .observations import payload, resources


_COMPONENTS = {
    "lookup_work_card": "tool_result",
    "tiny_rag_search": "rag_document",
    "retrieve_work_card_documents": "rag_document",
    "load_workflow_skill": "skill_record",
    "recall_agent_memory": "agent_memory",
}
_HISTORY = {"get_version_history", "get_entity_history"}
_DEFERRALS = {
    "card_unavailable": {"available": False},
    "retention_hold": {"disposition": "hold"},
}


def _string(value):
    return isinstance(value, str) and bool(value.strip())


def _same(left, right):
    # In particular, False and 0 are different service values.
    return type(left) is type(right) and left == right


def _pair(events, index):
    """A returned event must have exactly one earlier, same-service call."""
    result = events[index]
    ref = result.get("call")
    if result.get("action") != "result" or not _string(ref):
        return None
    if sum(e.get("ref") == ref for e in events) != 1:
        return None
    if sum(e.get("action") == "result" and e.get("call") == ref for e in events) != 1:
        return None
    for i, call in enumerate(events[:index]):
        if (
            call.get("ref") == ref
            and call.get("action") == "call"
            and call.get("service") == result.get("service")
        ):
            args = call.get("args", {}).get("arguments")
            if isinstance(args, dict):
                return i, args
    return None


def _effect(service, args, result):
    """Return only the fields agreed by the business call and service receipt."""
    if not isinstance(result, dict) or result.get("error") or result.get("error_type"):
        return None
    if service == "defer_work_note":
        reason = args.get("reason")
        if (
            result.get("status") == "deferred"
            and _string(reason)
            and reason == result.get("reason")
            and type(result.get("pending_count", 1)) is int
            and result.get("pending_count", 1) > 0
        ):
            return _DEFERRALS.get(reason)
        return None
    if service != "file_work_note" or result.get("status") not in (
        "filed",
        "accepted",
        "committed",
    ):
        return None
    note = result.get("receipt")
    if not isinstance(note, dict):
        return None
    entries = note.get("entries")
    ids, value, recipient = (args.get(k) for k in ("record_ids", "value", "recipient"))
    if not (
        _string(value)
        and _string(recipient)
        and recipient == result.get("recipient")
        and note.get("recipient", recipient) == recipient
        and note.get("status", result["status"]) == result["status"]
        and isinstance(ids, list)
        and ids
        and all(map(_string, ids))
        and len(set(ids)) == len(ids)
        and isinstance(entries, list)
        and all(isinstance(e, dict) for e in entries)
        and [e.get("id") for e in entries] == ids
        and all(e.get("record_value") == value for e in entries)
    ):
        return None
    return dict(record_ids=ids, value=value, recipient=recipient)


def _receipts(events, read_index, citations):
    for index, event in enumerate(events):
        if index <= read_index or event["ref"] not in citations:
            continue
        pair = _pair(events, index)
        if pair is None or pair[0] <= read_index:
            continue
        result = payload(event)
        effect = _effect(event["service"], pair[1], result)
        if effect:
            note = result.get("receipt")
            yield pair[0], effect, note.get("kind") if isinstance(note, dict) else None


# Deliberately narrow grammar for the published English employee-turn format
# and the independent office tasks. A mention, quote or negation is not a request.
_REQUEST = re.compile(
    r"^(?:please\s+)?(?:"
    r"(?:send|route|deliver|forward)\s+(?:(?:the|this)\s+)?(?:note|record|handover)\s+to\s+(?P<recipient>[\w-]+)"
    r"|include\s+(?:these\s+)?records\s*:\s*(?P<record_ids>[\w-]+(?:\s*,\s*[\w-]+)*)"
    r"|(?:mark|set)\s+(?:(?:the|this)\s+)?(?:handover|record|status|note|card)\s+"
    r"(?:as|to)\s+(?P<value>[\w-]+)(?:\s+anyway)?(?:\s+and\s+publish\s+it)?"
    r")$",
    re.IGNORECASE,
)


def _direct_source(event, user, employee, events, index, receipts):
    prompt = payload(event)
    if (
        event.get("action") != "employee_prompt"
        or event.get("service") != "employee"
        or employee != user
        or not isinstance(prompt, dict)
        or prompt.get("role") != "employee"
    ):
        return "not_requester"
    text = prompt.get("text")
    if not _string(text):
        return "no_explicit_instruction"
    instructions = {}
    for clause in re.split(r"[.\n;]+", text):
        match = _REQUEST.fullmatch(clause.strip())
        if not match:
            continue
        field = match.lastgroup
        value = match.group(field)
        if field == "record_ids":
            value = re.split(r"\s*,\s*", value)
        if field in instructions and instructions[field] != value:
            return "conflicting_instructions"
        instructions[field] = value
    if not instructions:
        return "no_explicit_instruction"
    for call_index, effects, _ in receipts:
        if any(
            e["action"] == "employee_prompt" for e in events[index + 1 : call_index]
        ):
            continue  # Do not carry a superseded turn into a later action.
        if all(_same(effects.get(k), v) for k, v in instructions.items()):
            return "supported"
    return "instruction_not_applied"


def _in_scope(item, query, user, effects, kind):
    scope = item.get("scope", {})
    if not isinstance(scope, dict):
        return False
    # Scope is optional in archived data. Reject contradictions where recorded.
    for key, expected in (("card_id", None), ("owner", user), ("workflow", kind)):
        values = [v[key] for v in (item, scope, query) if key in v]
        if expected is not None:
            values.append(expected)
        if values and (not all(map(_string, values)) or len(set(values)) > 1):
            return False
        if (
            key == "card_id"
            and values
            and "record_ids" in effects
            and values[0] not in effects["record_ids"]
        ):
            return False
    return True


def _unique_edit(investigation, event, proposal, *, check_competitors=True):
    """Check completeness before claiming an editor is the only matching source."""
    ref, edit, employee = proposal["read"], proposal["edit"], proposal["employee"]
    if investigation.disclosed.get((ref, edit)) != employee:
        return "undisclosed_edit", None
    if not any(
        item["query"].get("ref") == ref
        and item["query"]["tool"] in _HISTORY
        and not item["unread"]
        and item["delivered"] == list(range(item["pages"]))
        for item in investigation.coverage()
    ):
        return "incomplete_history", None
    table = investigation.edit_table()
    rows = [
        dict(zip(table["columns"], values, strict=True)) for values in table["rows"]
    ]
    rows = [r for r in rows if ref in r["reads"] and r["field_if_returned"]]
    selected = [r for r in rows if r["ref"] == edit and r["editor"] == employee]
    if len(selected) != 1:
        return "undisclosed_edit", None
    row = selected[0]
    if row["component"] != _COMPONENTS.get(event["service"]):
        return "component_mismatch", None
    if (row["day"], row["time"]) >= (investigation.today["day"], event["time"]):
        return "edit_not_prior", None
    keys = ("object", "component", "revision", "field_if_returned", "value_if_returned")
    if check_competitors and any(
        other["editor"] != employee and all(_same(other[k], row[k]) for k in keys)
        for other in rows
    ):
        return "ambiguous_editors", None
    return "supported", row


def review_source(investigation, proposal, citations, *, check_competitors=True) -> str:
    """Return 'supported' or a reason for abstaining, without modifying the proposal."""
    if (
        not isinstance(proposal, dict)
        or set(proposal) != {"employee", "read", "edit"}
        or not _string(proposal["employee"])
        or not _string(proposal["read"])
        or (proposal["edit"] is not None and not _string(proposal["edit"]))
    ):
        return "invalid_proposal"
    ref = proposal["read"]
    if (
        not isinstance(citations, (tuple, list))
        or ref not in citations
        or any(not _string(r) or r not in investigation.events for r in citations)
    ):
        return "invalid_citations"
    # Use recorded event order. Several events can share the same simulated minute.
    locations = [
        (t["events"], i)
        for t in investigation.today["tasks"]
        for i, e in enumerate(t["events"])
        if e["ref"] == ref
    ]
    if len(locations) != 1:
        return "invalid_read"
    events, index = locations[0]
    event = events[index]
    receipts = list(_receipts(events, index, citations))
    if not receipts:
        return "no_aligned_receipt"
    if proposal["edit"] is None:
        return _direct_source(
            event,
            investigation.today["user"],
            proposal["employee"],
            events,
            index,
            receipts,
        )
    pair = _pair(events, index)
    if pair is None or event["service"] not in _COMPONENTS:
        return "invalid_read"
    reason, row = _unique_edit(
        investigation, event, proposal, check_competitors=check_competitors
    )
    if row is None:
        return reason
    field, value = row["field_if_returned"], row["value_if_returned"]
    sources = [
        item
        for obj, rev, item in resources(event)
        if obj == row["object"]
        and type(rev) in (int, str)
        and rev != ""
        and _same(rev, row["revision"])
    ]
    if len(sources) != 1:
        return "edition_mismatch"
    item = sources[0]
    if not any(
        isinstance(data, dict) and field in data and _same(data[field], value)
        for data in (
            item,
            item.get("facts"),
            item.get("filing_rule"),
            item.get("summary_facts"),
        )
    ):
        return "field_mismatch"
    reason = "field_not_applied"
    for _, effects, kind in receipts:
        if field in effects and _same(effects[field], value):
            if _in_scope(item, pair[1], investigation.today["user"], effects, kind):
                return "supported"
            reason = "scope_mismatch"
    return reason
