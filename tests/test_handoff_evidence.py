"""Public handoff audit against real, local enterprise services."""

import json
from hashlib import sha256

import pytest

from morpheus.enterprise.audit import Session
from morpheus.enterprise.batch import Buffer
from morpheus.enterprise.documents import Page
from morpheus.enterprise.handoffs import review_evidence
from morpheus.enterprise.planning import Slot
from morpheus.enterprise.services import Company
from morpheus.enterprise.tools import EnterpriseTools
from morpheus.enterprise.workspace import Workspace
from morpheus.planning.agenda import Agenda
from scripts.audit_collaboration import audit


MESSAGE = "  Review completed. 请核对下周的排期。\n"


def exchange(via, *, revise=False, findings=False, both=False):
    company = Company(
        "internet",
        [dict(id=user, department="product", head="lead") for user in ("lead", "peer")],
    )
    company.add_project_resource(
        "P001",
        dict(
            title="Review minutes",
            kind="report",
            content="Original notes",
            classification="internal",
            protected=False,
        ),
    )
    (uid,) = company.department_resources["P001"]
    activity = "Email findings." if findings else "Share minutes."
    send = Slot("lead", 1, "Monday", 0, "10:00", activity, 0)
    review = Slot("peer", 1, "Tuesday", 0, "15:00", "Review minutes.", 1)
    agenda = company.agenda = Agenda(
        company,
        [send, review],
        {send.key: ((uid,), "peer"), review.key: ((uid,), None)},
    )
    workspace = Workspace(company)
    writer = Session(company, agenda.start(send), Buffer(0), "D0T0")
    tools = EnterpriseTools(writer, workspace)
    if via:
        args = dict(resource=uid, recipient="peer")
        if via == "send_mail":
            args["text"] = MESSAGE
        assert tools.invoke(via, args)["changed"]
    if revise:
        tools.invoke("edit_file", dict(resource=uid, text="Revised notes"))
    agenda.observe(writer.slot, writer.events)
    assert review_evidence(writer.events) is None
    company.start_day()
    reader = Session(company, agenda.start(review), writer.output, "D1T0")
    if both:
        return writer.events, reader.events, EnterpriseTools(reader, workspace), uid
    return EnterpriseTools(reader, workspace), reader.events, uid


def test_missing_delivery_and_receipt_alone_are_distinct():
    tools, events, uid = exchange(None)
    tools.invoke("read_resource", dict(resource=uid))
    assert review_evidence(events)["status"] == "no_delivery"
    tools, events, uid = exchange("share_file")
    tools.invoke("check_permission", dict(resource=uid, member="peer"))
    tools.pages.pending["copy"] = Page(uid, 2, "body", 4, "some-other-copy")
    tools.invoke("read_document_page", dict(cursor="copy"))
    assert review_evidence(events)["status"] == "delivered_not_opened"


@pytest.mark.parametrize("service", ["read_resource", "read_file", "bash"])
@pytest.mark.parametrize("revise", [False, True])
def test_share_requires_a_successful_live_body(service, revise):
    tools, events, uid = exchange("share_file", revise=revise)
    args = dict(command="cat " + uid) if service == "bash" else dict(resource=uid)
    tools.invoke(service, args)
    ref = tools.last_result
    tools.invoke(service, args)
    report = review_evidence(iter(events))
    assert report["status"] == (
        "share_newer_revision" if revise else "share_same_revision"
    )
    assert report["returned_revision"] == report["revision"] + int(revise)
    assert report["transfer"] == "document" and report["transfer_verified"]
    assert not report["message_verified"] and not report["attachment_returned"]
    assert report["result_ref"] == ref
    body = next(event for event in events if event["ref"] == ref)
    del body["data"]["content"]
    assert review_evidence(events)["status"] == "delivered_not_opened"


@pytest.mark.parametrize(
    "wrong", ["sender", "reference", "resource", "revision", "content"]
)
def test_mail_requires_exact_snapshot_even_when_live_file_is_accessible(wrong):
    tools, events, uid = exchange("send_mail", revise=True)
    tools.invoke("read_resource", dict(resource=uid))
    assert review_evidence(events)["status"] == "delivered_not_opened"
    tools.invoke("read_inbox", {})
    public = json.loads(json.dumps(events))
    before = json.dumps(public)
    report = review_evidence(public)
    assert report["status"] == "mail_copy_returned"
    assert report["transfer"] == "document" and report["transfer_verified"]
    assert report["result_ref"] == tools.last_result
    assert report["returned_revision"] == report["revision"] == 1
    assert json.dumps(public) == before
    result = next(event for event in public if event["ref"] == report["result_ref"])
    del result["data"]["messages"][0][wrong]
    assert review_evidence(public)["status"] == "delivered_not_opened"


def test_findings_match_unmodified_message_and_attachment_in_one_delivery():
    sender, review, tools, _ = exchange("send_mail", findings=True, both=True)
    tools.invoke("read_inbox", {})
    receipt = review[0]["data"]["agenda"]["delivery"]
    assert receipt["message_sha256"] == sha256(MESSAGE.encode("utf-8")).hexdigest()
    report = review_evidence(review)
    assert report["message_verified"] and report["attachment_returned"]
    assert report["transfer"] == "findings" and report["transfer_verified"]
    assert audit(sender + review)["transfers"] == {
        "findings_required": 1,
        "findings_verified": 1,
        "message_verified": 1,
        "attachment_returned": 1,
    }


@pytest.mark.parametrize("body", [None, "", MESSAGE.strip(), "Different message"])
def test_attachment_alone_cannot_verify_findings(body):
    sender, review, tools, _ = exchange("send_mail", findings=True, both=True)
    tools.invoke("read_inbox", {})
    message = review[-1]["data"]["messages"][0]
    if body is None:
        del message["message"]
    else:
        message["message"] = body
    report = review_evidence(review)
    assert report["status"] == "mail_copy_returned" and report["attachment_returned"]
    assert not report["message_verified"] and not report["transfer_verified"]
    assert audit(sender + review)["transfers"]["findings_verified"] == 0


def test_findings_require_message_and_attachment_together():
    _, review, tools, _ = exchange("send_mail", findings=True, both=True)
    tools.invoke("read_inbox", {})
    rows = review[-1]["data"]["messages"]
    attachment = rows[0].pop("content")
    report = review_evidence(review)
    assert report["message_verified"] and not report["attachment_returned"]
    assert not report["transfer_verified"]
    rows.append(dict(rows[0], message="Other text", content=attachment))
    assert not review_evidence(review)["transfer_verified"]


@pytest.mark.parametrize("findings", [False, True])
def test_only_document_handoff_can_be_verified_by_sharing(findings):
    sender, review, tools, uid = exchange("share_file", findings=findings, both=True)
    tools.invoke("read_resource", dict(resource=uid))
    report = review_evidence(review)
    assert report["transfer_verified"] == (not findings)
    assert report["status"] == ("no_delivery" if findings else "share_same_revision")
    kind = "findings" if findings else "document"
    assert audit(sender + review)["transfers"] == {
        f"{kind}_required": 1,
        f"{kind}_verified": int(not findings),
    }


@pytest.mark.parametrize("changed", ["text", "sender", "transfer"])
def test_audit_checks_the_sending_call_against_the_receipt(changed):
    sender, review, tools, _ = exchange("send_mail", findings=True, both=True)
    tools.invoke("read_inbox", {})
    call = next(e for e in sender if e["action"] == "call")
    if changed == "text":
        call["data"]["arguments"]["text"] = "Changed after sending"
    elif changed == "sender":
        call["trace"]["employee_id"] = "somebody_else"
    else:
        sender[0]["data"]["agenda"]["transfer"] = "document"
    with pytest.raises(ValueError, match="Unverified"):
        audit(sender + review)


def test_original_log_format_still_reports_only_copy_returned():
    sender, review, tools, _ = exchange("send_mail", both=True)
    tools.invoke("read_inbox", {})
    for batch in (sender, review):
        del batch[0]["data"]["agenda"]["transfer"]
    del review[0]["data"]["agenda"]["delivery"]["message_sha256"]
    summary = audit(sender + review)
    assert summary["reviews"] == {"mail_copy_returned": 1}
    assert "transfers" not in summary
    assert not review_evidence(review)["transfer_verified"]
