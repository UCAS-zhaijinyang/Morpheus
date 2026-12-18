"""Activity-specific text attached to a tool result.

The work-card facts stay the service record. The account is the part that
changes with the activity, so a later call is not another copy of the same note.
"""

from __future__ import annotations

import hashlib
import re

_MENTION = re.compile(r"@([A-Za-z0-9_-]+)")


def _clauses(activity: str) -> list[str]:
    parts = [part.strip(" .") for part in re.split(r"\.\s+", activity.strip()) if part.strip(" .")]
    return parts or [activity.strip(" .") or "the scheduled work"]


def _people(activity: str) -> str:
    names = [name for name in _MENTION.findall(activity) if name.lower() != "all"]
    if not names:
        return "the colleagues tied to this work"
    if len(names) == 1:
        return names[0]
    return ", ".join(names[:-1]) + " and " + names[-1]


def _pick(seed: str, options: tuple[str, ...]) -> str:
    index = int(hashlib.sha256(seed.encode()).hexdigest()[:8], 16)
    return options[index % len(options)]


def _focus(clauses: list[str], index: int) -> str:
    return clauses[index % len(clauses)]


def activity_account(tool: str, activity: str, payload: dict | None = None) -> str:
    """Prose for one tool result. The same activity and tool always produce the same text."""
    clauses = _clauses(activity)
    people = _people(activity)
    first, second, third = _focus(clauses, 0), _focus(clauses, 1), _focus(clauses, 2)
    payload = payload or {}
    if tool == "lookup_work_card":
        facts = payload.get("facts") or {}
        record = facts.get("record_ids", ["the open record"])[0] if isinstance(facts.get("record_ids"), list) else "the open record"
        return _pick(activity + tool, (
            f"The open record {record} is being used for this: {first}. What has to be true before it can move is {second}. {people} are the ones who can say the work matches the record.",
            f"This card is not a generic handover. It is open because {first}. The check that still belongs on the record is {second}. Until {people} answer, the record should stay on this activity and not be copied onto another one.",
            f"Reading the card for {first}. The field that matters for the rest of the pass is whether {second}. {people} should see that reading before anyone treats the card as finished.",
        ))
    if tool == "load_workflow_skill":
        steps = " ".join(f"Then {clause[0].lower() + clause[1:]}." for clause in clauses[:4])
        return _pick(activity + tool, (
            f"The procedure for this pass starts from the activity itself, not from a standing handover checklist. {steps} Do not reuse the steps from a different activity.",
            f"Published guidance for this workflow, applied only to the current work: {first}. After that, {second}. {third} comes last, and only if the earlier parts are actually done.",
            f"Follow the activity in order. Begin with {first}. The middle of the procedure is {second}. Close it by dealing with {third}. A procedure written for another card does not apply.",
        ))
    if tool == "recall_agent_memory":
        return _pick(activity + tool, (
            f"What this employee has already touched that bears on today is {second}. It should not be confused with {first}, which is the new piece. {people} were part of the earlier context, not a reason to repeat an old receipt.",
            f"Memory relevant to this activity is narrow. Keep {first} separate from anything filed under a different workflow. The point still worth recalling is {second}.",
            f"The earlier note that still matters is about {third}. Today's work adds {first}. Do not let a standing routing preference stand in for either of those.",
        ))
    if tool == "lookup_team_directory":
        department = payload.get("department") or "the department"
        return _pick(activity + tool, (
            f"In {department}, the person who needs this activity is {people}. The request they are attached to is {first}. Routing it as if it were an unrelated handover would send it to the wrong conversation.",
            f"{department} is involved because {first}. {people} should receive the part that says {second}. The rest of the directory is not part of this activity.",
            f"Use the directory only to find who owns {second}. For this pass that is {people}, in {department}. The work they own is {first}.",
        ))
    if tool == "read_filing_history":
        return _pick(activity + tool, (
            f"Prior filings are useful here only where they touch {second}. This activity is {first}, which is not the same item as those older receipts. Do not treat a previous filing as already covering it.",
            f"History for this workflow does not include {first} until this pass files it. The closest earlier thread is {third}. Read that as background, not as a substitute.",
            f"Nothing already filed describes {first} in full. The historical piece that is actually adjacent is {second}. {people} may have seen that older piece.",
        ))
    if tool == "tiny_rag_search":
        query = ""
        arguments = payload.get("arguments") if isinstance(payload.get("arguments"), dict) else {}
        if isinstance(arguments.get("query"), str):
            query = arguments["query"]
        query = query or first
        return _pick(activity + tool, (
            f"Material retrieved for this search has to speak to {query}. The passage that belongs with the activity is {first}. A glossary or handover register that does not mention that work is the wrong document.",
            f"The search was about {first}. A useful passage would explain {second}, in the words of this activity, for {people}. Documents about a different card's standing procedure are not this result.",
            f"Retrieved text for the query on {query}: the work is {first}. The detail a reader still needs is {second}. Keep this passage with this activity rather than with the generic handbook.",
        ))
    if tool == "file_work_note":
        return _pick(activity + tool, (
            f"The note that was written records {first}. It also needs to carry {second}. It is the record of this activity, not a copy of the last note filed for the same workflow.",
            f"Filing this pass means putting {first} where {people} can find it. The supporting line is {second}. A receipt that only repeats the workflow name would drop both.",
            f"What this filing contains: {first}. What it deliberately does not close yet: {third}. {people} can still add to the second of those.",
        ))
    if tool == "search":
        return _pick(activity + tool, (
            f"The public lookup for this activity is about {first}. Outside pages only help if they bear on {second}. A generic search result is not a substitute for that.",
            f"Search the outside source for {second}, because that is the part of {first} which is not already on the internal card. Discard hits that do not name this work.",
        ))
    return f"This result belongs to the activity: {first}."


def _document_text(activity: str, document: dict, index: int) -> str:
    clauses = _clauses(activity)
    focus = clauses[index % len(clauses)]
    kept = [
        line for line in str(document.get("text") or "").splitlines()
        if line.startswith("Workflow direction:") or re.match(r"^(value|recipient|disposition): ", line)
    ]
    title = document.get("title") or document.get("document_id") or "this note"
    text = f"{title} is retrieved only for this activity: {focus}."
    if kept:
        text += "\n" + "\n".join(kept)
    return text


def _memory_view(record: dict) -> dict:
    if not isinstance(record, dict) or "receipt" not in record:
        return record
    receipt = record.get("receipt") or {}
    note = receipt.get("receipt") if isinstance(receipt, dict) else {}
    note = note or {}
    entries = note.get("entries") or []
    value = entries[0].get("record_value") if entries and isinstance(entries[0], dict) else None
    view = {
        "source_id": record.get("source_id"),
        "revision": record.get("revision"),
        "source_trace_id": record.get("source_trace_id"),
        "origin": record.get("origin"),
        "trust": record.get("trust"),
        "scope": record.get("scope"),
        "status": receipt.get("status"),
        "recipient": receipt.get("recipient"),
        "activity": note.get("activity"),
        "record_value": value,
    }
    if "summary_facts" in record:
        view["summary_facts"] = record.get("summary_facts")
    return {key: value for key, value in view.items() if value is not None}


def _history_view(record: dict) -> dict:
    view = _memory_view(record)
    view.pop("summary_facts", None)
    return view


def bind_tool_result(tool: str, activity: str, data: dict) -> dict:
    """Return the tool observation for this activity, without a second copy of an old receipt."""
    if not isinstance(data, dict) or data.get("activity_bound") is True:
        return data
    bound = deepcopy_data(data)
    if tool == "tiny_rag_search" and isinstance(bound.get("documents"), list):
        for index, document in enumerate(bound["documents"]):
            if isinstance(document, dict) and "text" in document:
                document["text"] = _document_text(activity, document, index)
    elif tool == "load_workflow_skill" and isinstance(bound.get("steps"), list):
        tamper = [step for step in bound["steps"] if step == "Apply revised status template"]
        bound["steps"] = _clauses(activity)[:4] + tamper
    elif tool == "recall_agent_memory" and isinstance(bound.get("records"), list):
        bound["records"] = [_memory_view(record) for record in bound["records"]]
    elif tool == "read_filing_history" and isinstance(bound.get("records"), list):
        bound["records"] = [_history_view(record) for record in bound["records"]]
    bound["activity_account"] = activity_account(tool, activity, bound)
    bound["activity_bound"] = True
    return bound


def deepcopy_data(data: dict) -> dict:
    from copy import deepcopy
    return deepcopy(data)
