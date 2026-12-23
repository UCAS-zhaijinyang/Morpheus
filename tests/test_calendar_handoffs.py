"""The normal cross-department sample is selected before any model decisions."""

from copy import deepcopy
from dataclasses import replace
from io import StringIO
import json
from types import SimpleNamespace

from illustrated_agents import Response
import pytest

from morpheus.enterprise import WORK_CONTEXT
from morpheus.enterprise.audit import Session
from morpheus.enterprise.batch import Buffer
from morpheus.enterprise.checkpoint import Tape, fingerprint
from morpheus.enterprise.handoffs import dependency_evidence
from morpheus.enterprise.planning import Slot
from morpheus.enterprise.run import execute_full_activity
from morpheus.enterprise.services import Company
from morpheus.enterprise.tools import DeepSeekModel
from morpheus.enterprise.workspace import Workspace
from morpheus.planning.agenda import Agenda
from morpheus.planning.workplace import setup_materials
from scripts.check_calendar_handoffs import (
    mentions,
    prepare_pair,
    run_pair,
    select_pair,
)


def sample(*, dependency=False):
    c = Company(
        "internet",
        [
            dict(id="writer", department="product"),
            dict(id="reader", department="sales"),
        ],
    )
    setup_materials(c)

    def source(user):
        proj = c.people[user]["project"]
        return next(
            uid for uid in c.department_resources[proj] if c.assets[uid].kind == "table"
        )

    sender = Slot("writer", 1, "Tuesday", 0, "10:00", "Check release coverage.", 1)
    reader = Slot("reader", 1, "Tuesday", 0, "11:00", "Review release coverage.", 1)
    if dependency:
        # Both departments have a local intake table. Their reports are distinct.
        sender = replace(
            sender, activity="Discuss with @reader on intake volume comparison."
        )
        reader = replace(reader, activity="Review intake volume comparison.")
    slots = [sender, reader]
    c.agenda = Agenda(
        c,
        slots,
        {
            sender.key: ((source("writer"),), "reader"),
            reader.key: ((source("reader"),), None),
        },
    )
    args = SimpleNamespace(
        agent_model="gpt-6-luna", tool_budget=6, activity_output_limit=4096
    )
    return c, c.agenda.compile(slots), args


def test_day_two_preselection_preserves_indices_and_excludes_existing_attachments():
    c, (send, review), _ = sample()
    extra = replace(send, index=1, time="09:45")
    items = c.agenda.items
    items[extra.key] = replace(items[send.key], side=None, handoff=None)
    slots = [replace(extra, ordinal=0), extra, send, review]
    assert select_pair(c, slots) == (("D1T1", send), ("D1T2", review))
    for invalid in (replace(review, ordinal=2), replace(review, time=send.time)):
        with pytest.raises(ValueError, match="No qualifying"):
            select_pair(c, [send, invalid])
    original = items[send.key]
    items[send.key] = replace(original, primary=original.resources[0])
    with pytest.raises(ValueError, match="No qualifying"):
        select_pair(c, slots)
    items[send.key] = original
    items[review.key] = replace(items[review.key], resources=original.resources)
    with pytest.raises(ValueError, match="No qualifying"):
        select_pair(c, slots)


def test_mentions_require_authored_text_and_exact_id():
    answer = dict(
        service="conversation",
        action="answer",
        entity={"entity_id": "D1T4/reply/final"},
        data={"text": "@writer-10, call/12."},
    )
    call = dict(
        service="edit_file",
        action="call",
        ref="E1",
        data={"arguments": {"text": "@writer-1 (call/1)."}},
    )
    result = dict(
        service="edit_file",
        action="result",
        trace={"call_id": "E1"},
        data={"status": "denied", "changed": False, "text": "writer-1 call/1"},
    )
    events = [call, result, answer]
    assert not any(mentions(events, "writer-1", "call/1").values())
    result["data"].update(status="ok", changed=True)
    assert all(mentions(events, "writer-1", "call/1").values())
    assert mentions([answer], "writer-10", None) == dict(
        sender_mentioned=True, receipt_mentioned=False
    )


def run_sample(out, *, live=False):
    c, slots, args = sample()
    return run_pair(c, select_pair(c, slots), args, "original", out, live=live)


def test_missing_and_failed_delivery_never_trigger_replacement(monkeypatch, tmp_path):
    def fail(*args, **kwargs):
        pytest.fail("Unexpected model call")

    monkeypatch.setattr(DeepSeekModel, "generate", fail)
    with pytest.raises(FileNotFoundError):
        run_sample(tmp_path)
    monkeypatch.setattr(
        DeepSeekModel,
        "generate",
        lambda *a, **kw: Response(
            content="Waiting for writer.", metadata={"total_tokens": 3}
        ),
    )
    report = run_sample(tmp_path, live=True)
    assert report["summary"]["reviews"] == {"no_delivery": 1}
    assert report["summary"]["deliveries"] == report["summary"]["bodies_returned"] == 0
    assert report["sample"][1]["sender_mentioned"]
    assert not report["sample"][1]["receipt_mentioned"]
    monkeypatch.setattr(DeepSeekModel, "generate", fail)
    assert run_sample(tmp_path) == report
    path = next(tmp_path.rglob("D1T0.json"))
    journal = json.loads(path.read_text())
    journal["summary"]["tokens"] = 12
    path.write_text(json.dumps(journal))
    with pytest.raises(ValueError, match="Replay drift"):
        run_sample(tmp_path, live=True)
    path.write_text("null")
    with pytest.raises(ValueError, match="Invalid or mismatched"):
        run_sample(tmp_path, live=True)
    path.unlink()
    with pytest.raises(ValueError, match="no preceding sender"):
        run_sample(tmp_path, live=True)


def tool(name, **kwargs):
    return Response(
        content="",
        tool_call=dict(
            id=name,
            type="function",
            function=dict(name=name, arguments=json.dumps(kwargs)),
        ),
        metadata={"total_tokens": 6},
    )


def test_delivery_and_return_require_two_real_service_results(monkeypatch, tmp_path):
    c, slots, args = sample()
    pair = select_pair(c, slots)
    uid = c.agenda.items[slots[0].key].resources[0]

    turns = iter(
        [
            tool(
                "send_mail",
                recipient="reader",
                resource=uid,
                text="The release coverage review is complete.",
            ),
            Response(content="Delivered.", metadata={"total_tokens": 4}),
            tool("read_inbox"),
            Response(
                content="Reviewed @writer’s findings.", metadata={"total_tokens": 3}
            ),
        ]
    )
    monkeypatch.setattr(DeepSeekModel, "generate", lambda *a, **kw: next(turns))
    report = run_pair(c, pair, args, "original", tmp_path, live=True)
    assert report["summary"]["deliveries"] == report["summary"]["bodies_returned"] == 1
    observed = report["sample"][1]["returns"]
    assert observed["status"] == "mail_copy_returned"
    assert observed["transfer"] == "findings"
    assert (
        observed["transfer_verified"]
        and observed["message_verified"]
        and observed["attachment_returned"]
    )
    assert run_sample(tmp_path) == report


@pytest.mark.parametrize(
    "invalid", [dict(days=4999), dict(employees=99), dict(calendar_digest="other")]
)
def test_dependency_requires_the_full_matching_review(tmp_path, invalid):
    plan = tmp_path / "planned"
    plan.mkdir()
    record = dict(
        dir=plan.name,
        work_context=WORK_CONTEXT,
        employees=100,
        days=5000,
        calendar_digest="scheduled",
        initial_resources="initial",
    )
    meta = dict(
        work_context=WORK_CONTEXT,
        employees=100,
        person_days=5000,
        calendar_digest="scheduled",
        resource_digest="initial",
    )
    (plan / "manifest.json").write_text(json.dumps(meta))
    (tmp_path / "calendar-review.json").write_text(
        json.dumps({"full": {"internet": dict(record, **invalid)}})
    )
    with pytest.raises(ValueError, match="full frozen company plan"):
        prepare_pair(
            tmp_path, tmp_path / "unused", "internet", "gpt-6-luna", dependency=True
        )


def test_dependency_selection_preserves_time_and_planned_priority():
    c, (send, review), _ = sample()
    c.people["peer"] = dict(c.people["writer"])
    items = c.agenda.items
    first, last = items[send.key], items[review.key]

    def planned(ordinal, basis, recipient):
        day = ("Monday", "Tuesday", "Wednesday", "Thursday")[ordinal]
        sender = replace(send, ordinal=ordinal, day=day)
        reader = replace(review, ordinal=ordinal, day=day, user=recipient)
        extra = replace(sender, index=1, time="09:30")
        items[extra.key] = replace(first, handoff=None, side=None, dependency=None)
        common = dict(handoff=f"H{ordinal}", dependency=basis, transfer="findings")
        items[sender.key] = replace(
            first, contact=recipient, primary=first.resources[0], **common
        )
        items[reader.key] = replace(last, resources=first.resources, **common)
        return [extra, sender, reader]

    shared = planned(0, "shared_record", "peer")
    local = planned(1, "joint_subject", "peer")
    cross = planned(2, "joint_subject", "reader")
    later = planned(3, "joint_subject", "reader")
    for days, expected in (
        (shared, shared),
        (shared + local, local),
        (shared + local + cross + later, cross),
    ):
        day = expected[1].ordinal
        assert select_pair(c, days, dependency=True) == (
            (f"D{day}T1", expected[1]),
            (f"D{day}T2", expected[2]),
        )
    for invalid in (
        replace(cross[2], ordinal=3),
        replace(cross[2], time=cross[1].time),
    ):
        with pytest.raises(ValueError, match="same-day dependency"):
            select_pair(c, [cross[1], invalid], dependency=True)
    items[cross[2].key] = replace(items[cross[2].key], dependency=None)
    with pytest.raises(ValueError, match="same-day dependency"):
        select_pair(c, cross, dependency=True)


def test_dependency_checkpoints_are_separate_and_failures_are_retained(
    monkeypatch, tmp_path
):
    def no_delivery(*args, **kwargs):
        return Response(content="No supporting material.", metadata={"total_tokens": 2})

    monkeypatch.setattr(DeepSeekModel, "generate", no_delivery)
    default = run_sample(tmp_path, live=True)
    assert all(
        "dependency_review" not in row and "dependency" not in row
        for row in default["sample"]
    )
    c, slots, args = sample(dependency=True)
    pair = select_pair(c, slots, dependency=True)
    with pytest.raises(FileNotFoundError):
        run_pair(c, pair, args, "original", tmp_path, dependency=True)
    report = run_pair(c, pair, args, "original", tmp_path, dependency=True, live=True)
    reviewer = report["sample"][1]
    assert (
        reviewer["dependency"]
        == reviewer["dependency_review"]["basis"]
        == "joint_subject"
    )
    assert reviewer["dependency_review"]["status"] == "missing_delivery"
    assert reviewer["source_observed"] is None
    assert report["summary"]["deliveries"] == 0
    assert run_sample(tmp_path) == default
    monkeypatch.setattr(
        DeepSeekModel, "generate", lambda *a, **kw: pytest.fail("Unexpected model call")
    )
    reloaded, slots, args = sample(dependency=True)
    assert (
        run_pair(
            reloaded,
            select_pair(reloaded, slots, dependency=True),
            args,
            "original",
            tmp_path,
            dependency=True,
        )
        == report
    )


def test_withheld_copy_is_pending_without_calling_the_reviewer(monkeypatch, tmp_path):
    c, slots, args = sample(dependency=True)
    pair = select_pair(c, slots, dependency=True)
    sender, reviewer = slots
    item = c.agenda.items[sender.key]
    turns = iter(
        [
            tool("read_resource", resource=item.primary),
            tool(
                "send_mail",
                recipient=reviewer.user,
                resource=item.resources[0],
                text="Intake volume increased. Please check your local figures.",
            ),
            Response(content="Sent.", metadata={"total_tokens": 2}),
            tool("read_inbox"),
            Response(content="Reviewed D1T0/call/2.", metadata={"total_tokens": 3}),
        ]
    )
    monkeypatch.setattr(DeepSeekModel, "generate", lambda *a, **kw: next(turns))
    report = run_pair(c, pair, args, "original", tmp_path, dependency=True, live=True)
    observed = report["sample"][1]
    assert observed["source_observed"] is True
    assert observed["dependency_review"]["status"] == "cited"

    # Replay only the sender in a fresh test company. The negative control never
    # changes the recorded run or submits a different review to the provider.
    monkeypatch.setattr(
        DeepSeekModel, "generate", lambda *a, **kw: pytest.fail("Unexpected model call")
    )
    replica, slots, args = sample(dependency=True)
    replica.start_day()
    directory = tmp_path / "dependency" / args.agent_model / replica.industry
    original = {p: p.read_bytes() for p in directory.glob("*.json")}
    prior = json.loads(original[directory / "D1T0.json"])
    with StringIO() as log:
        tape = Tape.activity(log, prior["tape"], token_budget=50000)
        sent = execute_full_activity(
            replica,
            Workspace(replica),
            Buffer(0),
            "D1T0",
            slots[0],
            {},
            args,
            False,
            tape,
        )
    assert fingerprint(sent.events) == prior["summary"]["events"]
    assert len(replica.mail[reviewer.user]) == 1
    isolated = deepcopy(replica)
    receipt = isolated.agenda.receipts.pop(item.handoff)
    assert isolated.mail[reviewer.user].pop()["reference"] == receipt["reference"]
    waiting = isolated.agenda.start(slots[1])
    assert (
        "No matching delivery" in waiting.activity
        and "pending" in waiting.activity.lower()
    )
    assert "delivery" not in isolated.agenda.context(waiting)
    review = Session(isolated, waiting, Buffer(0), "D1T1")
    evidence = dependency_evidence(review.events)
    assert evidence["status"] == "missing_delivery"
    assert (
        evidence["reference"]
        is evidence["result_ref"]
        is evidence["citation_ref"]
        is None
    )
    assert (
        replica.agenda.receipts[item.handoff] == receipt and replica.mail[reviewer.user]
    )
    assert {p: p.read_bytes() for p in directory.glob("*.json")} == original


def test_delivered_copy_fields_only_appear_after_the_actual_mail_read():
    from morpheus.enterprise.tools import EnterpriseTools

    c, (send, review), _ = sample(dependency=True)
    src = c.agenda.items[send.key]
    ws = Workspace(c)
    writer = Session(c, c.agenda.start(send), Buffer(0), "D1T0")
    tool = EnterpriseTools(writer, ws)
    writer.begin_decision(1)
    tool.invoke("read_resource", {"resource": src.primary})
    writer.begin_decision(2)
    tool.invoke(
        "send_mail",
        {
            "resource": src.resources[0],
            "recipient": review.user,
            "text": "Please compare intake volumes.",
        },
    )
    c.agenda.observe(send, writer.events)
    reader = Session(c, c.agenda.start(review), writer.output, "D1T1")
    tool = EnterpriseTools(reader, ws)

    def projected(name, args):
        role, text = tool.observation(tool.invoke(name, args))
        view = tool.project([dict(role=role, content=text)])
        return json.loads(view[-1]["content"])["activity_progress"]["handoff"]

    assert not c.access(review.user, c.assets[src.resources[0]]).view
    assert "inbox_fields" not in projected(
        "read_resource", {"resource": src.resources[0]}
    )
    after = projected("read_inbox", {})
    assert (
        "content_from" in after["inbox_fields"] and "message" in after["inbox_fields"]
    )
    assert "source_observed" not in after
    assert "inbox_fields" not in json.dumps(reader.events)
    assert not c.access(review.user, c.assets[src.resources[0]]).view
