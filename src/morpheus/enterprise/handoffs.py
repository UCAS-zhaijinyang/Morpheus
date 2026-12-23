"""Evidence returned to a scheduled reviewer, derived only from public events."""

from hashlib import sha256
import re


DEPENDENCIES = ("shared_record", "joint_subject", "shared_evidence")


def original_primary(agenda):
    """Return the live ID only while the planned record itself is available."""
    primary = agenda.get("primary")
    if (
        primary
        and primary in agenda.get("resources", ())
        and not any(
            copy.get("current") == primary for copy in agenda.get("working_copies", ())
        )
    ):
        return primary
    return None


def _results(events, activity):
    """Pair successful results with earlier calls by the same employee."""
    owner = activity["trace"]
    calls = {}
    for event in events:
        trace = event["trace"]
        if (
            trace["trace_id"] != owner["trace_id"]
            or trace["employee_id"] != owner["employee_id"]
        ):
            continue
        if event["action"] == "call":
            calls[event["ref"]] = event
        elif event["action"] == "result":
            call = calls.pop(trace.get("call_id"), None)
            if (
                call
                and call["service"] == event["service"]
                and event["data"].get("status", "ok") == "ok"
            ):
                yield call, event


def _direct_read(call, data, primary):
    args = call["data"]["arguments"]
    direct = (
        call["service"] in ("read_resource", "read_file", "query_table")
        and args.get("resource") == primary
    )
    shell = call["service"] == "bash" and args.get("command", "").split() == [
        "cat",
        primary,
    ]
    if not (direct or shell) or data.get("resource") != primary:
        return False
    # Tasks and configurations expose live state instead of a text body.
    if data.get("kind") in ("task", "config"):
        return bool(data.get("owner") and data.get("stage"))
    return isinstance(data.get("content"), str)


def _versioned_results(batch):
    """Require an actual service result from the decision that made the call."""
    for call, result in _results(batch, batch[0]):
        decision = call["trace"].get("interaction_id")
        revision = result["data"].get("revision")
        if (
            decision
            and decision == result["trace"].get("interaction_id")
            and type(revision) is int
            and revision > 0
        ):
            yield call, result, decision, revision


def source_observed(events, primary, reference, *, require_revision=False):
    """Check the sender's live read and, for shared work, the delivered edit.

    Sibling calls are selected together. An edit can precede a send within
    one batch, but cannot rely on a read from that same decision.
    """
    batch = list(events)
    if not primary or not reference or not batch or batch[0]["action"] != "activity":
        return False
    positions = {e["ref"]: i for i, e in enumerate(batch)}
    reads = []
    edits = []
    for call, result, decision, revision in _versioned_results(batch):
        data = result["data"]
        start, end = positions[call["ref"]], positions[result["ref"]]
        if _direct_read(call, data, primary):
            reads.append((end, decision, revision))
            continue
        service = call["service"]
        if not (
            service in ("edit_file", "send_mail")
            and data.get("status") == "ok"
            and data.get("changed") is True
            and data.get("operation") == service
            and data.get("reference") == call["entity"]["entity_id"]
            and data.get("resource") == call["data"]["arguments"].get("resource")
        ):
            continue
        if service == "edit_file":
            if data["resource"] == primary and any(
                seen < start and earlier != decision and old < revision
                for seen, earlier, old in reads
            ):
                edits.append((end, revision))
        elif data["reference"] == reference and data.get("delivery_id") == reference:
            if require_revision:
                return data["resource"] == primary and any(
                    edited < start and new == revision for edited, new in edits
                )
            return any(
                seen < start and earlier != decision for seen, earlier, _ in reads
            )
    return False


def review_evidence(events):
    """Verify what the service returned, without inferring adoption or causality.

    A mailbox snapshot requires the exact sender and delivery identity. A share
    grants live access, so a later version may be returned instead. A page
    cursor, archived attachment or metadata lookup cannot prove a live read.
    For a findings handoff the body must match the sent text in the same
    message as the attachment. Legacy rows still report the observed copy,
    without claiming that an unspecified business requirement was satisfied.
    """
    stream = iter(events)
    activity = next((e for e in stream if e["action"] == "activity"), None)
    agenda = activity["data"].get("agenda", {}) if activity else {}
    if agenda.get("side") != "review":
        return None
    transfer = agenda.get("transfer")
    delivery = agenda.get("delivery") or {}
    via = delivery.get("via")
    uid, revision = delivery.get("resource"), delivery.get("revision")
    reference = delivery.get("reference")
    report = dict(
        handoff=agenda["handoff"],
        transfer=transfer,
        message_verified=False,
        attachment_returned=False,
        transfer_verified=False,
        via=via,
        resource=uid,
        revision=revision,
        reference=reference,
        status="no_delivery",
        result_ref=None,
        returned_revision=None,
    )
    if not (
        via in ("send_mail", "share_file")
        and reference
        and uid
        and type(revision) is int
        and revision > 0
    ):
        return report
    report["status"] = "delivered_not_opened"
    for call, event in _results(stream, activity):
        args = call["data"]["arguments"]
        service, data = event["service"], event["data"]
        if via == "send_mail":
            if service != "read_inbox":
                continue
            for msg in data.get("messages", ()):
                if not (
                    msg.get("reference") == reference
                    and msg.get("sender") == agenda["contact"]
                    and msg.get("resource") == uid
                    and msg.get("revision") == revision
                ):
                    continue
                text = msg.get("message")
                verified = bool(
                    isinstance(text, str)
                    and text.strip()
                    and sha256(text.encode("utf-8")).hexdigest()
                    == delivery.get("message_sha256")
                )
                report["message_verified"] |= verified
                if not isinstance(msg.get("content"), str):
                    continue
                # A matching message in one row and a matching attachment in
                # another cannot jointly establish delivery of the findings.
                report.update(
                    status="mail_copy_returned",
                    attachment_returned=True,
                    transfer_verified=transfer == "document"
                    or (transfer == "findings" and verified),
                    returned_revision=revision,
                    result_ref=event["ref"],
                )
                if verified or transfer != "findings":
                    return report
            continue
        direct = (
            service in ("read_resource", "read_file") and args.get("resource") == uid
        )
        shell = service == "bash" and args.get("command", "").split() == ["cat", uid]
        returned = data.get("revision")
        if not (
            (direct or shell)
            and data.get("resource") == uid
            and isinstance(data.get("content"), str)
            and type(returned) is int
            and returned >= revision
        ):
            continue
        report.update(
            status="share_same_revision"
            if returned == revision
            else "share_newer_revision",
            returned_revision=returned,
            result_ref=event["ref"],
            transfer_verified=transfer == "document",
        )
        break
    return report


def dependency_evidence(events):
    """Report verifiable stages of a required review, never semantic adoption.

    A citation is only the exact receipt in the reviewer's final response
    after the matching message and attachment were returned together. When
    both employees assess the same record, the reviewer must also have read
    that record directly. Either read can come first.
    """
    batch = list(events)
    if not batch or batch[0]["action"] != "activity":
        return None
    activity = batch[0]
    agenda = activity["data"].get("agenda", {})
    basis = agenda.get("dependency")
    if agenda.get("side") != "review" or basis not in DEPENDENCIES:
        return None
    delivery = agenda.get("delivery") or {}
    review = review_evidence(batch)
    reference = review["reference"]
    report = dict(
        basis=basis,
        status="missing_delivery",
        reference=reference,
        result_ref=None,
        citation_ref=None,
    )
    if basis == "shared_evidence":
        report["primary_result_ref"] = None
    if (
        review["transfer"] != "findings"
        or review["via"] != "send_mail"
        or review["status"] == "no_delivery"
    ):
        return report
    if delivery.get("source_observed") is not True:
        return dict(report, status="unverified_source")
    if not review["transfer_verified"]:
        return dict(report, status="not_retrieved")
    report.update(status="retrieved", result_ref=review["result_ref"])
    if basis == "shared_evidence":
        primary = original_primary(agenda)
        if (
            not primary
            or primary != agenda["resources"][0]
            or primary != delivery.get("source_resource")
        ):
            return report
        for call, result, _, _ in _versioned_results(batch):
            if _direct_read(call, result["data"], primary):
                report["primary_result_ref"] = result["ref"]
                break
        if not report["primary_result_ref"]:
            return report
    owner = activity["trace"]
    citation = re.compile(rf"(?<![\w/-]){re.escape(reference)}(?![\w/-])")
    pending = {review["result_ref"]}
    if report.get("primary_result_ref"):
        pending.add(report["primary_result_ref"])
    for event in batch:
        if event["ref"] in pending:
            pending.remove(event["ref"])
        elif (
            not pending
            and event["service"] == "conversation"
            and event["action"] == "answer"
            and event["trace"]["trace_id"] == owner["trace_id"]
            and event["trace"]["employee_id"] == owner["employee_id"]
            and event["entity"]["entity_id"] == f"{owner['trace_id']}/reply/final"
            and citation.search(event["data"].get("text", ""))
        ):
            report.update(status="cited", citation_ref=event["ref"])
            break
    return report
