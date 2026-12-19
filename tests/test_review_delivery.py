"""Business receipts and evidence available to an authorized reviewer."""

import json
from dataclasses import replace

import pytest

from morpheus.enterprise.audit import Output, Session
from morpheus.enterprise.batch import Buffer, CalendarBatch
from morpheus.enterprise.diagnostics import Request, activity_check, check_request
from morpheus.enterprise.planning import Slot
from morpheus.enterprise.services import Company
from morpheus.enterprise.tools import EnterpriseTools
from morpheus.enterprise.workspace import Workspace
from morpheus.planning.agenda import Agenda


def office(recipient, *, mail=False):
    co = Company(
        "finance",
        [
            dict(id=u, department="review", head="owner")
            for u in ("owner", "sender", "reader", "peer")
        ],
    )
    co.add_project_resource(
        "P001",
        dict(
            title="Review minutes",
            kind="report",
            content="Minutes as delivered",
            protected=False,
            classification="internal",
        ),
    )
    uid = co.department_resources["P001"][0]
    co.assets[uid].readers.append("reader")
    slots = [
        Slot(
            "sender",
            1,
            "Monday",
            0,
            "10:00",
            "Email findings." if mail else "Discuss findings.",
            0,
        ),
        Slot(recipient, 1, "Tuesday", 0, "10:00", "Review the minutes.", 1),
    ]
    co.agenda = Agenda(
        co, slots, {slots[0].key: ((uid,), recipient), slots[1].key: ((uid,), None)}
    )
    send, review = co.agenda.compile(slots)
    writer = Session(co, co.agenda.start(send), Buffer(0), "D0T0")
    return co, uid, writer, review


@pytest.mark.parametrize(
    "recipient,reason",
    [
        ("owner", "recipient_is_owner"),
        ("reader", "reader_already_listed"),
        ("peer", None),
    ],
)
def test_share_receipt_does_not_treat_unchanged_access_as_delivery(recipient, reason):
    co, uid, writer, review = office(recipient)
    tool = EnterpriseTools(writer, Workspace(co))
    result = tool.invoke("share_file", dict(resource=uid, recipient=recipient))
    wire = json.loads(tool.observation(result)[1])
    co.agenda.observe(writer.slot, writer.events)
    receipt = co.agenda.context(co.agenda.start(review)).get("delivery")
    assert result["status"] == "ok" and not co.mail[recipient]
    assert result["changed"] == bool(receipt) == (reason is None)
    assert not writer.effects[-1]["findings"]
    assert result.get("unchanged_reason") == wire.get("unchanged_reason") == reason
    if reason:
        assert result["notification_sent"] is wire["notification_sent"] is False
        assert co.state_revision == 0 and co.assets[uid].revision == 1
        assert not co.collaborations["sender"]
    else:
        assert receipt["reference"] == result["reference"] and co.state_revision == 1


@pytest.mark.parametrize("newer", [0, 4, 5, 9])
def test_review_inbox_retains_exact_older_copy_without_duplicate_or_live_replacement(
    newer,
):
    co, uid, writer, review = office("reader", mail=True)
    ws = Workspace(co)
    tool = EnterpriseTools(writer, ws)
    args = dict(resource=uid, recipient="reader", text="Review these minutes")
    sent = tool.invoke("send_mail", args)
    co.agenda.observe(writer.slot, writer.events)
    tool.invoke("edit_file", dict(resource=uid, text="Later changes"))
    for j in range(newer):
        tool.invoke("send_mail", dict(args, text=f"Later update {j}"))
    co.start_day()
    reader = Session(co, co.agenda.start(review), writer.output, "D1T0")
    tools = EnterpriseTools(reader, ws)
    result = tools.invoke("read_inbox", {})
    messages = result["messages"]
    assert messages[-5:] == co.mail["reader"][-5:]
    assert len(messages) == min(newer + 1, 6)
    assert messages[0]["reference"] == sent["delivery_id"]
    assert messages[0]["content"] == "Minutes as delivered"
    assert messages[0]["revision"] == 1 and co.assets[uid].revision == 2
    assert len({m["reference"] for m in messages}) == len(messages)
    assert json.loads(tools.observation(result)[1])["messages"][0] == messages[0]
    assert tools.invoke("read_inbox", {})["status"] == "already_returned"


@pytest.mark.parametrize(
    "mismatch",
    ["reference", "resource", "revision", "via", "contact", "side", "mailbox"],
)
def test_review_does_not_expand_inbox_on_mismatch(mismatch):
    co, uid, writer, review = office("reader", mail=True)
    ws = Workspace(co)
    tool = EnterpriseTools(writer, ws)
    args = dict(resource=uid, recipient="reader", text="Review these minutes")
    tool.invoke("send_mail", args)
    co.agenda.observe(writer.slot, writer.events)
    for i in range(6):
        tool.invoke("send_mail", dict(args, text=f"Unrelated {i}"))
    current = co.agenda.start(review)
    meta = co.agenda.context(current)
    if mismatch in ("contact", "side"):
        meta[mismatch] = "different"
    elif mismatch == "mailbox":
        co.mail["peer"].append(co.mail["reader"].pop(0))
    else:
        meta["delivery"][mismatch] = "different"
    session = Session(co, current, writer.output, "D1T0")
    assert (
        EnterpriseTools(session, ws).invoke("read_inbox", {})["messages"]
        == co.mail["reader"][-5:]
    )


def test_noop_receipt_cannot_confirm_or_cancel_an_earlier_handoff():
    co, uid, writer, review = office("reader")
    tools = EnterpriseTools(writer, Workspace(co))
    args = dict(resource=uid, recipient="reader")
    earlier = tools.invoke("send_mail", dict(args, text="For review"))
    duplicate = tools.invoke("share_file", args)
    wire = json.loads(tools.observation(duplicate)[1])
    assert wire["notification_sent"] is wire["handoff_recorded"] is False
    assert "did not deliver" in wire["summary"]
    co.agenda.observe(writer.slot, writer.events)
    receipt = co.agenda.context(co.agenda.start(review))["delivery"]
    assert receipt["reference"] == earlier["delivery_id"]
    assert len(co.mail["reader"]) == 1


def test_malformed_append_version_is_explained_without_rewriting_the_request():
    co, uid, writer, _ = office("reader")
    tools = EnterpriseTools(writer, Workspace(co))
    before = co.assets[uid].content
    args = dict(resource=uid, text="Update", append_to_revision=before)
    bad = tools.invoke("edit_file", args)
    wire = json.loads(tools.observation(bad)[1])
    assert wire["status"] == "revision_conflict" and wire["revision"] == 1
    assert "append_to_revision" in wire["argument_error"]
    assert before not in wire["argument_error"]
    assert co.assets[uid].content == before and co.state_revision == 0
    assert not writer.effects[-1]["executed"] and not writer.effects[-1]["change"]
    stale = tools.invoke("edit_file", dict(args, append_to_revision="0"))
    assert stale == {"status": "revision_conflict", "revision": 1}
    assert co.state_revision == 0
    ok = tools.invoke("edit_file", dict(args, append_to_revision="1"))
    assert ok["changed"] and ok["appended_to"] == 1
    assert co.assets[uid].content == before + "\nUpdate" and co.state_revision == 1


@pytest.mark.parametrize(
    "recipient,mail,clarified",
    [
        ("owner", False, True),
        ("reader", False, True),
        ("peer", False, False),
        ("owner", True, False),
    ],
)
def test_review_clarification_uses_only_the_live_named_recipient(
    recipient, mail, clarified
):
    co, uid, writer, _ = office(recipient, mail=mail)
    original = co.agenda.items[writer.slot.key]
    assert writer.activity.startswith(original.text)
    assert (f"only to @{recipient}." in writer.activity) == clarified
    assert original.text.count(f"@{recipient}") == 1
    assert co.state_revision == 0 and not co.mail and not co.agenda.receipts
    assert co.assets[uid].readers == ["reader"]
    if recipient == "peer" and not mail:
        co.assets[uid].readers.append("peer")
        assert "only to @peer." in co.agenda.start(writer.slot).activity
        assert co.agenda.items[writer.slot.key] == original


@pytest.mark.parametrize(
    "ending,expected",
    [
        ("model", "no_matching_request"),
        ("no_progress", "stopped_before_request"),
        ("tool_budget", "stopped_before_request"),
        ("token_budget", "stopped_before_request"),
        ("report_repair", "unclassified"),
    ],
)
def test_ending_does_not_invent_an_attempt_or_explain_a_real_service_failure(
    ending, expected
):
    co, uid, writer, _ = office("reader")
    tools = EnterpriseTools(writer, Workspace(co))
    req = Request(uid, ("share_file", "send_mail"), "reader")
    tools.invoke("bash", dict(command="unavailable"))
    assert check_request(writer.events, req, ending)["result"] == expected
    tools.invoke("share_file", dict(resource=uid, recipient="reader"))
    assert check_request(writer.events, req, ending)["result"] == "unchanged"
    tools.invoke("send_mail", dict(resource=uid, recipient="reader", text="a" * 4097))
    err = check_request(writer.events, req, ending)
    assert err["result"] == "argument_or_version_error"
    assert err["attempts"][-1]["text_length"] == 4097
    tools.invoke("send_mail", dict(resource=uid, recipient="reader", text="Review"))
    done = check_request(writer.events, req, ending)
    assert done["result"] == "completed" and len(done["attempts"]) == 3


def test_private_check_keeps_recipient_mismatches_and_duplicates_separate():
    co, uid, writer, _ = office("reader")
    tools = EnterpriseTools(writer, Workspace(co))
    writer.execution = dict(ending="model")
    assert activity_check(writer)["scope"] == "unclassified"
    co.agenda.counts.clear()
    calls = []
    for person in ("peer", "reader", "reader"):
        tools.invoke("send_mail", dict(resource=uid, recipient=person, text="Review"))
        calls.append(tools.last_result)
    info = activity_check(writer)
    assert info["requests"][0]["result"] == "completed"
    assert info["other_changes"] == [calls[0], calls[2]]
    assert not any(r["realized"] for r in writer.effects)
    assert "other_changes" not in json.dumps(writer.events)
    co.agenda.items[writer.slot.key] = replace(
        co.agenda.items[writer.slot.key], text="Different."
    )
    assert activity_check(writer)["scope"] == "changed_objective"


def test_private_check_recognizes_actual_service_permission_denial():
    co, uid, writer, _ = office("owner")
    co.assets[uid].revoked.append("sender")
    tools = EnterpriseTools(writer, Workspace(co))
    before = co.assets[uid].content
    result = tools.invoke(
        "edit_file", dict(resource=uid, text="Review", append_to_revision="1")
    )
    assert result["status"] == "denied"
    check = check_request(writer.events, Request(uid, ("edit_file",)), "model")
    assert check["result"] == "permission_denied"
    assert co.assets[uid].content == before


def test_private_check_does_not_score_a_replacement_against_the_original():
    co, uid, writer, _ = office("reader")
    co.agenda.counts.clear()
    co.agenda.live.clear()
    co.execute("owner", "delete_file", {"resource": uid}, "prior")
    co.start_day()
    current = co.agenda.start(writer.slot)
    assert current.activity.startswith(co.agenda.items[current.key].text)
    replacement = co.successors[uid]
    session = Session(co, current, Buffer(0), "D1T0")
    session.execution = dict(ending="model")
    receipt = EnterpriseTools(session, Workspace(co)).invoke(
        "send_mail", dict(resource=replacement, recipient="reader", text="For review")
    )
    assert receipt["changed"]
    info = activity_check(session)
    assert info["scope"] == "changed_objective"
    assert not info["requests"] and "other_changes" not in info


def test_batch_flushes_private_execution_before_advertising_written_days(tmp_path):
    batch = CalendarBatch(tmp_path / "checkpoints")
    batch.day_count, batch.last = 1, None
    reports = []

    def capture(slot, queued):
        rows = (tmp_path / "private/execution.jsonl").read_text().splitlines()
        reports.append((batch.days, [json.loads(row) for row in rows]))

    batch.report = capture
    with Output(tmp_path, True) as output:
        output.execution.write('{"trace":"D0T0"}\n')
        batch.day_written(output)
        assert reports == [(1, [{"trace": "D0T0"}])]
