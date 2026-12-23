"""Automatic review placements use a frozen pair, not another recent coworker."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from morpheus.enterprise import planning, run
from morpheus.enterprise.batch import Buffer
from morpheus.enterprise.planning import CASES, Placement, Slot, arrange
from morpheus.enterprise.services import Company
from morpheus.enterprise.workspace import Workspace
from morpheus.planning.agenda import Agenda
from morpheus.planning.workplace import setup_materials
from scripts.check_enterprise import planned_dependencies, planned_handoff_overlap


def team_review(monkeypatch):
    c = Company(
        "internet",
        [
            dict(id=u, department="support", head="lead")
            for u in ("lead", "peer", "a", "b")
        ],
    )
    setup_materials(c)
    task = next(x for x in c.assets.values() if x.kind == "task" and x.protected)
    reviewer = next(u for u in ("a", "b") if task.owner != u)
    send = Slot("lead", 1, "Friday", 0, "10:00", f"Review “{task.title}”.", 4)
    # The sender's actual handoff falls outside the generic last-five window.
    later = [
        replace(send, time=f"{10 + i}:00", index=i, activity="Check notes.")
        for i in range(1, 7)
    ]
    peer = Slot("peer", 1, "Friday", 0, "17:00", "Check notes.", 4)
    review = Slot(
        reviewer, 2, "Monday", 0, "10:00", f"Check the status of “{task.title}”.", 5
    )
    slots = [send, *later, peer, review]
    draft = {s.key: ((task.id,), reviewer if s == send else None) for s in slots}
    c.agenda = Agenda(c, slots, draft)
    monkeypatch.setattr(planning, "CATALOG", [CASES["meeting_resolution"]])
    return c, c.agenda.compile(slots), task.id


def test_named_source_beats_recency_and_attachment_without_changing_the_agenda(
    monkeypatch,
):
    c, slots, uid = team_review(monkeypatch)
    before = c.agenda.digest(slots)
    send, review = slots[0], slots[-1]
    source = c.agenda.items[send.key]
    assert source.dependency == "shared_evidence"
    assert source.primary == uid != source.resources[0]
    (row,) = arrange(c, slots, count=1)
    assert row == Placement("meeting_resolution", review, send, uid, source.handoff)
    assert [row] == arrange(c, slots, count=1)
    assert planned_handoff_overlap(c, slots, [row])["same_primary_cross_day"] == 1
    assert before == c.agenda.digest(slots)
    assert not c.agenda.live and not c.mail
    # The explicit interface is a separate experiment. Do not rewrite its editor.
    (manual,) = arrange(
        c,
        slots,
        specified=[dict(case=row.case, target=review.key, editor=slots[-2].key)],
    )
    assert manual.editor == slots[-2] and not manual.handoff
    # Only the private publication record describes the planned linkage.
    monkeypatch.setattr(run, "delegate", lambda *args, **kwargs: None)
    buffer = Buffer(0)
    session = run.execute_full_activity(
        c,
        Workspace(c),
        buffer,
        "D4T0",
        send,
        {send.key: [row]},
        SimpleNamespace(agent_model=None, tool_budget=12, activity_output_limit=4096),
        True,
        None,
    )
    assert buffer.placements[0]["planned_handoff"] == source.handoff
    assert "planned_handoff" not in str(session.events)
    assert row.case not in str(session.events)
    assert not c.agenda.receipts


@pytest.mark.parametrize(
    "fault", ["unavailable", "not_permitted", "other_primary", "wrong_sender"]
)
def test_other_coworkers_and_references_cannot_stand_in_for_the_source(
    monkeypatch, fault
):
    c, slots, uid = team_review(monkeypatch)
    source = c.agenda.items[slots[0].key]
    if fault == "unavailable":
        c.assets[uid].deleted = True
    elif fault == "not_permitted":
        monkeypatch.setattr(
            c, "can_publish", lambda editor, *args: editor != slots[0].user
        )
    elif fault == "other_primary":
        c.agenda.items[slots[0].key] = replace(source, primary=source.resources[0])
        with pytest.raises(ValueError, match="original source"):
            planned_dependencies(c, slots)
    else:
        c.agenda.items[slots[0].key] = replace(source, contact="peer")
    with pytest.raises(ValueError, match="only 0 eligible"):
        arrange(c, slots, count=1)


def test_unrelated_tasks_on_one_generic_file_do_not_become_independent_reviews():
    c = Company("ai", [dict(id=u, department="support") for u in ("a", "b")])
    setup_materials(c)
    uid = c.department_resources["P001"][0]
    slots = [
        Slot("a", 1, "Monday", 0, "10:00", "Review release coverage.", 0),
        Slot("b", 1, "Monday", 0, "11:00", "Check payment schedules.", 0),
    ]
    draft = {s.key: ((uid,), "b" if s.user == "a" else None) for s in slots}
    agenda = Agenda(c, slots, draft)
    assert agenda.counts["handoffs"] == 1
    assert all(not obj.dependency for obj in agenda.items.values())


def test_pair_day_is_reserved_before_a_different_case_can_consume_it():
    sender = Slot("a", 1, "Monday", 0, "10:00", "Check work.", 0)
    review = replace(sender, user="b", time="11:00")
    same_day = replace(review, index=1, time="12:00")
    other_day = replace(same_day, ordinal=1, day="Tuesday")
    pair = Placement("a", review, sender, "R1", "H1")
    other = Placement("b", other_day, other_day)
    for seed in range(24):
        rows = planning._select(
            {"a": [pair], "b": [other, Placement("b", same_day, same_day)]}, seed, 2
        )
        assert set(rows) == {pair, other}
        assert planning._select({"a": [pair], "b": [other]}, seed, 1) == [pair]
