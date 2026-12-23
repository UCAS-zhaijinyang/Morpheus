"""Dependency evidence from local service events, independent of model answers."""

from hashlib import sha256

import pytest

from morpheus.enterprise.audit import Session, tag
from morpheus.enterprise.batch import Buffer
from morpheus.enterprise.handoffs import dependency_evidence, source_observed
from morpheus.enterprise.planning import Slot
from morpheus.enterprise.services import Company
from morpheus.enterprise.tools import EnterpriseTools
from morpheus.enterprise.workspace import Workspace
from morpheus.planning.agenda import Agenda
from scripts.audit_collaboration import audit


def exchange(
    *,
    basis="joint_subject",
    kind="table",
    service="read_resource",
    edit=None,
    send=3,
    retrieve=True,
    observed=True,
):
    """Create the expected public agenda independently of the planner."""
    company = Company(
        "internet",
        [dict(id=u, head="lead", department="sales") for u in ("lead", "peer")],
    )
    assets = {
        a.kind: a.id for a in company.assets.values() if a.classification == "internal"
    }
    primary = assets[kind]
    attachment = assets["report"]
    space, output = Workspace(company), Buffer(0)
    meta = dict(handoff="H1", transfer="findings", dependency=basis)
    writer = Session(
        company, Slot("lead", 1, "Monday", 0, "10:00", "Review.", 0), output, "D0T1"
    )
    writer.events[0]["data"]["agenda"] = dict(
        meta,
        resources=list(dict.fromkeys((attachment, primary))),
        primary=primary,
        side="send",
        contact="peer",
    )
    tools = EnterpriseTools(writer, space)
    if service:
        writer.begin_decision(1)
        args = (
            dict(command=f"cat {primary}")
            if service == "bash"
            else dict(resource=primary)
        )
        tools.invoke(service, args)
    if edit:
        writer.begin_decision(edit)
        assert tools.invoke(
            "edit_file", dict(resource=primary, text="Revised minutes")
        )["changed"]
    review = dict(meta, resources=[primary], side="review", contact="lead")
    if send:
        writer.begin_decision(send)
        text = "Weekly report ready for review."
        receipt = tools.invoke(
            "send_mail", dict(resource=attachment, recipient="peer", text=text)
        )
        assert receipt["changed"]
        review["delivery"] = dict(
            via="send_mail",
            resource=attachment,
            revision=receipt["revision"],
            reference=receipt["reference"],
            message_sha256=sha256(text.encode()).hexdigest(),
            source_observed=observed,
        )
    reader = Session(
        company, Slot("peer", 1, "Monday", 1, "12:00", "Check.", 0), output, "D0T2"
    )
    reader.events[0]["data"]["agenda"] = review
    if retrieve:
        reader.begin_decision(1)
        EnterpriseTools(reader, space).invoke("read_inbox", {})
    return writer.events, reader


def answer(reader, pattern="[{ref}].", *, final=True):
    reference = reader.events[0]["data"]["agenda"].get("delivery", {}).get("reference")
    reader.begin_decision(2)
    return reader.emit(
        "conversation",
        "answer",
        tag(reader.trace + ("/reply/final" if final else "/reply/0"), "output"),
        {"text": pattern.format(ref=reference)},
    )


@pytest.mark.parametrize(
    "service,kind",
    [
        ("read_file", "file"),
        ("query_table", "table"),
        ("read_resource", "table"),
        ("read_resource", "config"),
        ("bash", "task"),
        ("bash", "article"),
    ],
)
def test_live_source_and_exact_receipt_citation(service, kind):
    sender, reader = exchange(service=service, kind=kind)
    assert dependency_evidence(sender) is None
    report = dependency_evidence(iter(reader.events))
    assert report["status"] == "retrieved" and not report["citation_ref"]
    assert report["result_ref"] == reader.events[-1]["ref"]
    ref = answer(reader)
    report = dependency_evidence(reader.events)
    assert report["status"] == "cited" and report["citation_ref"] == ref
    assert audit(sender + reader.events)["dependencies"] == {
        "required": 1,
        "joint_subject": 1,
        "cited": 1,
    }


@pytest.mark.parametrize(
    "options,stage",
    [
        (dict(send=None), "missing_delivery"),
        (dict(service=None, observed=False), "unverified_source"),
        (dict(send=1, observed=False), "unverified_source"),
        (dict(retrieve=False), "not_retrieved"),
    ],
)
def test_citation_cannot_replace_a_missing_prerequisite(options, stage):
    sender, reader = exchange(**options)
    answer(reader)
    assert dependency_evidence(reader.events)["status"] == stage
    assert audit(sender + reader.events)["dependencies"][stage] == 1


@pytest.mark.parametrize(
    "pattern", ["{ref}0", "other/{ref}", "{ref}/result", "sender: lead", "{ref}-old"]
)
def test_partial_identifiers_and_earlier_answers_are_not_citations(pattern):
    sender, reader = exchange()
    answer(reader, final=False)
    answer(reader, pattern)
    assert audit(sender + reader.events)["dependencies"]["retrieved"] == 1


@pytest.mark.parametrize(
    "fault", ["before", "other_employee", "other_trace", "wrong_message", "no_copy"]
)
def test_only_the_reviewers_final_answer_after_verified_retrieval_counts(fault):
    sender, reader = exchange()
    message = reader.events[-1]["data"]["messages"][0]
    answer(reader)
    if fault == "before":
        reader.events.insert(1, reader.events.pop())
    elif fault == "other_employee":
        reader.events[-1]["trace"]["employee_id"] = "lead"
    elif fault == "other_trace":
        reader.events[-1]["trace"]["trace_id"] = "D0T3"
    elif fault == "wrong_message":
        message["message"] = "A different conclusion."
    else:
        del message["content"]
    stage = "not_retrieved" if fault in ("wrong_message", "no_copy") else "retrieved"
    assert dependency_evidence(reader.events)["status"] == stage


@pytest.mark.parametrize(
    "edit,send,verified", [(None, 2, False), (1, 2, False), (2, 2, True), (2, 3, True)]
)
def test_shared_record_requires_a_real_edit_and_delivered_edition(edit, send, verified):
    sender, reader = exchange(
        basis="shared_record", kind="report", edit=edit, send=send, observed=verified
    )
    answer(reader)
    stage = "cited" if verified else "unverified_source"
    assert audit(sender + reader.events)["dependencies"] == {
        "required": 1,
        "shared_record": 1,
        stage: 1,
    }


@pytest.mark.parametrize("edit_decision,expected", [(1, False), (2, True)])
def test_planner_and_audit_agree_on_shared_record_provenance(edit_decision, expected):
    company = Company(
        "internet",
        [dict(id=u, head="lead", department="sales") for u in ("lead", "peer")],
    )
    report = next(
        a for a in company.assets.values() if a.kind == "report" and not a.protected
    )
    send = Slot(
        "lead", 1, "Monday", 0, "10:00", f"Prepare an update to “{report.title}”.", 0
    )
    review = Slot("peer", 1, "Monday", 0, "11:00", f"Review “{report.title}”.", 0)
    plan = company.agenda = Agenda(
        company,
        [send, review],
        {send.key: ((report.id,), "peer"), review.key: ((report.id,), None)},
    )
    assert plan.items[send.key].dependency == "shared_record"
    space = Workspace(company)
    writer = Session(company, plan.start(send), Buffer(0), "D0T1")
    tools = EnterpriseTools(writer, space)
    writer.begin_decision(1)
    original = tools.invoke("read_resource", dict(resource=report.id))
    writer.begin_decision(edit_decision)
    saved = tools.invoke("edit_file", dict(resource=report.id, text="Revised report"))
    writer.begin_decision(3)
    sent = tools.invoke(
        "send_mail",
        dict(resource=report.id, recipient="peer", text="Review the revised report."),
    )
    assert original["revision"] < saved["revision"] == sent["revision"]
    plan.observe(writer.slot, writer.events)
    reader = Session(company, plan.start(review), writer.output, "D0T2")
    receipt = reader.events[0]["data"]["agenda"]["delivery"]
    assert receipt["source_observed"] is expected
    assert receipt["reference"] == sent["reference"]
    reader.begin_decision(1)
    inbox = EnterpriseTools(reader, space).invoke("read_inbox", {})
    assert inbox["messages"][0]["content"] == "Revised report"
    answer(reader)
    status = "cited" if expected else "unverified_source"
    assert audit(writer.events + reader.events)["dependencies"][status] == 1


@pytest.mark.parametrize(
    "fault",
    ["failed", "unchanged", "different_revision", "wrong_resource", "late_edit"],
)
def test_changed_edit_receipt_cannot_backfill_a_shared_record(fault):
    sender, reader = exchange(basis="shared_record", kind="report", edit=2)
    edit = next(
        e for e in sender if e["action"] == "result" and e["service"] == "edit_file"
    )
    if fault == "failed":
        edit["data"]["status"] = "denied"
    elif fault == "unchanged":
        edit["data"]["changed"] = False
    elif fault == "different_revision":
        edit["data"]["revision"] += 1
    elif fault == "wrong_resource":
        edit["data"]["resource"] = "unrelated"
    else:
        sender.remove(edit)
        sender.insert(-1, edit)
    with pytest.raises(ValueError, match="Unverified sender"):
        audit(sender + reader.events)


@pytest.mark.parametrize(
    "fault",
    [
        "basis",
        "source_flag",
        "service",
        "resource",
        "decision",
        "sender",
        "late_result",
        "content",
    ],
)
def test_audit_recomputes_the_source_from_sender_events(fault):
    sender, reader = exchange()
    agenda = reader.events[0]["data"]["agenda"]
    read = next(e for e in sender if e["action"] == "result")
    if fault == "basis":
        agenda["dependency"] = "shared_record"
    elif fault == "source_flag":
        agenda["delivery"]["source_observed"] = False
    elif fault == "service":
        read["service"] = "check_permission"
    elif fault == "resource":
        read["data"]["resource"] = agenda["delivery"]["resource"]
    elif fault == "decision":
        del read["trace"]["interaction_id"]
    elif fault == "sender":
        read["trace"]["employee_id"] = "peer"
    elif fault == "late_result":
        sender.remove(read)
        sender.insert(-1, read)
    elif fault == "content":
        del read["data"]["content"]
    with pytest.raises(ValueError, match="Unverified sender"):
        audit(sender + reader.events)


def test_missing_call_and_ordinary_handoff_cannot_create_a_dependency():
    sender, reader = exchange()
    assert not source_observed(
        sender, sender[0]["data"]["agenda"]["primary"], "D0T1/call/99"
    )
    for events in (sender, reader.events):
        del events[0]["data"]["agenda"]["dependency"]
    del reader.events[0]["data"]["agenda"]["delivery"]["source_observed"]
    answer(reader)
    assert dependency_evidence(reader.events) is None
    assert "dependencies" not in audit(sender + reader.events)


def test_dependency_source_cannot_be_outside_the_senders_work():
    sender, reader = exchange()
    meta = sender[0]["data"]["agenda"]
    meta["resources"].remove(meta["primary"])
    with pytest.raises(ValueError, match="Invalid dependency source"):
        audit(sender + reader.events)
