"""Post-execution checks for scheduled work, independent of incident labels."""

from dataclasses import dataclass

from morpheus.enterprise.services import MAX_TEXT
from morpheus.enterprise.handoffs import dependency_evidence, review_evidence
from morpheus.planning.agenda import OBJECTIVES


@dataclass(frozen=True)
class Request:
    resource: str
    operations: tuple[str, ...]
    recipient: str | None = None


def template_requests(company, item):
    """Return None on ambiguity. A review or draft alone has no write obligation."""
    requests = []
    prefixes = tuple(p.split("{source}")[0] for p in OBJECTIVES["report"])
    if item.text.startswith(prefixes):
        # Coordination can move a different attachment to the head of the list.
        title = item.text.partition("“")[2].partition("”")[0]
        matches = [uid for uid in item.resources if company.assets[uid].title == title]
        if len(matches) != 1:
            return None
        requests.append(Request(matches[0], ("edit_file",)))
    if item.side == "send":
        # A new grant and a delivered copy both satisfy a share request.
        methods = ("send_mail",)
        if item.transfer == "document":
            methods += ("share_file",)
        requests.append(Request(item.resources[0], methods, item.contact))
    return requests


def check_request(events, request, ending):
    """Keep the final decision and all matching service attempts on separate axes."""
    calls = {e["ref"]: e for e in events if e["action"] == "call"}
    attempts = []
    for event in events:
        if event["action"] != "result" or event["service"] not in request.operations:
            continue
        call = calls[event["trace"]["call_id"]]
        if call["service"] != event["service"]:
            raise ValueError("Service mismatch between call and receipt")
        args = call["data"]["arguments"]
        args = args if isinstance(args, dict) else {}
        receipt = event["data"]
        status = receipt.get("status")
        # A resolved alias can differ from what the caller supplied.
        resource = receipt.get("resource", args.get("resource"))
        recipient = receipt.get("recipient", args.get("recipient"))
        if resource != request.resource or recipient != request.recipient:
            continue
        if status == "ok":
            if not receipt.get("changed"):
                outcome = "unchanged"
            elif event["service"] == "send_mail" and not receipt.get("delivery_id"):
                outcome = "missing_delivery_receipt"
            else:
                outcome = "completed"
        elif status == "denied":
            outcome = "permission_denied"
        elif status in ("invalid_arguments", "invalid_value", "revision_conflict"):
            outcome = "argument_or_version_error"
        else:
            outcome = "service_error"
        attempt = dict(ref=event["ref"], outcome=outcome, status=status)
        text = args.get("text")
        if (
            status == "invalid_arguments"
            and isinstance(text, str)
            and len(text) > MAX_TEXT
        ):
            attempt["text_length"] = len(text)
        attempts.append(attempt)
    if any(row["outcome"] == "completed" for row in attempts):
        result = "completed"
    elif attempts:
        result = attempts[-1]["outcome"]
    elif ending in ("tool_budget", "token_budget", "no_progress", "output_length"):
        result = "stopped_before_request"
    elif ending == "model":
        result = "no_matching_request"
    else:
        result = "unclassified"
    return dict(
        resource=request.resource,
        operations=request.operations,
        recipient=request.recipient,
        result=result,
        attempts=attempts,
    )


def activity_check(session):
    """Do not infer deliverables from free text or a runtime replacement."""
    agenda = session.company.agenda
    info = dict(trace=session.trace, **session.execution)
    # The review is verifiable even for free text or a rescheduled assignment.
    if review := review_evidence(session.events):
        info["handoff_review"] = review
        if review_dependency := dependency_evidence(session.events):
            info["dependency_review"] = review_dependency
    if not agenda or agenda.counts.get("model_objectives"):
        return dict(info, scope="unclassified", requests=[])
    item = agenda.items[session.slot.key]
    # Replacing a lost document preserves the original wording but changes
    # the resource ID. Its new copy cannot satisfy a check against the old ID.
    if not session.activity.startswith(item.text) or agenda.context(session.slot).get(
        "working_copies"
    ):
        return dict(info, scope="changed_objective", requests=[])
    requests = template_requests(session.company, item)
    if requests is None:
        return dict(info, scope="ambiguous", requests=[])
    checks = [check_request(session.events, r, info["ending"]) for r in requests]
    # A second delivery to the same person and a change to a different file
    # are both worth checking. Neither establishes a policy incident.
    matched = set()
    for check in checks:
        for row in check["attempts"]:
            if row["outcome"] == "completed":
                matched.add(row["ref"])
                break
    other_changes = [
        event["ref"]
        for event in session.events
        if event["action"] == "result"
        and event["data"].get("changed")
        and event["ref"] not in matched
    ]
    return dict(
        info, scope="original_template", requests=checks, other_changes=other_changes
    )
