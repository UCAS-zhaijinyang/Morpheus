"""Two public reads of one business record are independent of the mail copy."""

import pytest

from morpheus.enterprise.audit import Session, tag
from morpheus.enterprise.batch import Buffer
from morpheus.enterprise.handoffs import dependency_evidence
from morpheus.enterprise.planning import Slot
from morpheus.enterprise.services import Company
from morpheus.enterprise.tools import EnterpriseTools
from morpheus.enterprise.workspace import Workspace
from morpheus.planning.agenda import Agenda
from morpheus.planning.workplace import setup_materials
from scripts.audit_collaboration import audit
from scripts.check_calendar_handoffs import select_pair


def exchange(*, kind="table", local_first=False, replacement=None, send_decision=2):
    company = Company(
        "internet",
        [dict(id=u, head="lead", department="sales") for u in ("lead", "peer")],
    )
    setup_materials(company)
    source = next(
        a
        for a in company.assets.values()
        if a.kind == kind and a.classification == "internal"
    )
    send = Slot("lead", 1, "Monday", 0, "10:00", f"Check “{source.title}”.", 0)
    review = Slot("peer", 1, "Monday", 0, "11:00", f"Review “{source.title}”.", 0)
    plan = company.agenda = Agenda(
        company,
        [send, review],
        {send.key: ((source.id,), "peer"), review.key: ((source.id,), None)},
    )
    assert plan.items[send.key].dependency == "shared_evidence"
    for basis in (None, "shared_evidence"):
        assert select_pair(company, [send, review], dependency=True, basis=basis) == (
            ("D0T0", send),
            ("D0T1", review),
        )

    def replace_primary():
        company.successors[source.id] = next(
            uid
            for uid in company.department_resources[source.project]
            if uid != source.id and company.assets[uid].kind == kind
        )

    if replacement == "send":
        replace_primary()
    space = Workspace(company)
    writer = Session(company, plan.start(send), Buffer(0), "D0T0")
    context = writer.events[0]["data"]["agenda"]
    tools = EnterpriseTools(writer, space)
    writer.begin_decision(1)
    tools.invoke("read_resource", dict(resource=context["primary"]))
    writer.begin_decision(send_decision)
    receipt = tools.invoke(
        "send_mail",
        dict(
            resource=context["resources"][0],
            recipient="peer",
            text="Please check the figures.",
        ),
    )
    assert receipt["changed"]
    plan.observe(writer.slot, writer.events)
    if replacement == "review":
        replace_primary()
    reader = Session(company, plan.start(review), writer.output, "D0T1")
    agenda = reader.events[0]["data"]["agenda"]
    assert agenda["delivery"]["source_resource"] == context["primary"]
    tools = EnterpriseTools(reader, space)
    calls = [("read_inbox", {}), ("read_resource", dict(resource=agenda["primary"]))]
    for number, (operation, args) in enumerate(
        reversed(calls) if local_first else calls, 1
    ):
        reader.begin_decision(number)
        tools.invoke(operation, args)
    reader.begin_decision(3)
    reader.emit(
        "conversation",
        "answer",
        tag("D0T1/reply/final", "output"),
        dict(text=f"Reviewed {receipt['reference']}."),
    )
    return writer.events, reader.events


@pytest.mark.parametrize("kind", ["table", "file", "task", "config"])
@pytest.mark.parametrize("local_first", [False, True])
def test_independent_primary_and_message_can_be_read_in_either_order(kind, local_first):
    sender, reader = exchange(kind=kind, local_first=local_first)
    report = dependency_evidence(reader)
    local = next(
        e for e in reader if e["action"] == "result" and e["service"] == "read_resource"
    )
    assert report["primary_result_ref"] == local["ref"] != report["result_ref"]
    assert report["status"] == "cited"
    assert audit(sender + reader)["dependencies"] == {
        "required": 1,
        "shared_evidence": 1,
        "cited": 1,
    }


@pytest.mark.parametrize(
    "fault",
    [
        "missing",
        "failed",
        "metadata",
        "wrong_decision",
        "wrong_employee",
        "attachment",
        "late",
    ],
)
def test_inbox_and_citation_alone_do_not_establish_independent_review(fault):
    sender, reader = exchange()
    call, result = [
        e
        for e in reader
        if e["service"] == "read_resource" and e["action"] in ("call", "result")
    ]
    if fault == "missing":
        reader.remove(call)
        reader.remove(result)
    elif fault == "failed":
        result["data"]["status"] = "denied"
    elif fault == "metadata":
        del result["data"]["content"]
    elif fault == "wrong_decision":
        del result["trace"]["interaction_id"]
    elif fault == "wrong_employee":
        result["trace"]["employee_id"] = "lead"
    elif fault == "attachment":
        attachment = reader[0]["data"]["agenda"]["delivery"]["resource"]
        call["data"]["arguments"]["resource"] = result["data"]["resource"] = attachment
    else:
        reader.remove(result)
        reader.append(result)
    report = dependency_evidence(reader)
    assert report["status"] == "retrieved" and not report["citation_ref"]
    assert audit(sender + reader)["dependencies"]["retrieved"] == 1


@pytest.mark.parametrize(
    "options,stage",
    [
        (dict(send_decision=1), "unverified_source"),
        (dict(replacement="send"), "unverified_source"),
        (dict(replacement="review"), "retrieved"),
    ],
)
def test_shared_evidence_requires_the_original_source_and_an_earlier_decision(
    options, stage
):
    sender, reader = exchange(**options)
    report = dependency_evidence(reader)
    assert report["status"] == stage and not report["citation_ref"]
    assert audit(sender + reader)["dependencies"][stage] == 1


def test_reconstructed_source_id_must_match_the_receipt():
    sender, reader = exchange()
    receipt = reader[0]["data"]["agenda"]["delivery"]
    receipt["source_resource"] = receipt["resource"]
    assert dependency_evidence(reader)["status"] == "retrieved"
    with pytest.raises(ValueError, match="Unverified sender"):
        audit(sender + reader)
