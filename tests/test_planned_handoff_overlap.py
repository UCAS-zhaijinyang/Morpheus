"""Audit the frozen plan without consulting live state or an outcome label."""

from dataclasses import replace

import pytest

from morpheus.enterprise.planning import Placement, Slot
from morpheus.enterprise.services import Company
from morpheus.planning.agenda import Agenda
from morpheus.planning.workplace import setup_materials
from scripts.check_enterprise import planned_handoff_overlap


def plan(*, next_day=False, required=True):
    company = Company(
        "internet",
        [
            dict(id=user, department="engineering", head="sender")
            for user in ("sender", "reviewer", "colleague")
        ],
    )
    setup_materials(company)
    materials = company.department_resources["P001"]
    report = next(uid for uid in materials if company.assets[uid].kind == "report")
    other = next(uid for uid in materials if company.assets[uid].kind == "file")
    earlier = Slot("sender", 1, "Friday", 0, "10:00", "Check notes.", 4)
    peer = Slot("colleague", 1, "Friday", 0, "10:10", "Check notes.", 4)
    task = "Edit the report." if required else "Share the report."
    send = Slot("sender", 1, "Friday", 1, "10:20", task, 4)
    review = Slot("reviewer", 1, "Friday", 0, "11:20", "Review the report.", 4)
    if next_day:
        review = replace(review, week=2, day="Monday", ordinal=5)
    unrelated = replace(review, index=1, time="12:00")
    slots = [earlier, peer, send, review, unrelated]
    proposals = {s.key: ((report,), "reviewer" if s == send else None) for s in slots}
    company.agenda = Agenda(company, slots, proposals)
    source = company.agenda.items[send.key]
    assert source.handoff == company.agenda.items[review.key].handoff
    assert bool(source.dependency) == required
    # A second shared reference must not be counted as the primary record.
    for s in (send, review):
        item = company.agenda.items[s.key]
        company.agenda.items[s.key] = replace(item, resources=(report, other))
    return company, slots, report, other


@pytest.mark.parametrize("next_day", [False, True])
def test_distinguish_roster_activity_primary_material_and_day(next_day):
    company, slots, report, other = plan(next_day=next_day)
    earlier, peer, send, review, unrelated = slots
    before = company.agenda.digest(slots)
    rows = [
        Placement("meeting_resolution", review, send, report),
        Placement("meeting_resolution", review, send, other),
        Placement("meeting_resolution", review, earlier, report),
        Placement("meeting_resolution", review, peer, report),
        Placement("meeting_resolution", unrelated, send, report),
        Placement("attachment_audience", review, review, report),
        Placement("meeting_resolution", review, None, report),
    ]
    assert planned_handoff_overlap(company, slots, rows) == dict(
        planned=7,
        cross_employee=5,
        ever_same_pair=4,
        required_review=4,
        same_sender=3,
        same_send_slot=2,
        same_primary=1,
        cross_day=2 if next_day else 0,
        same_primary_cross_day=int(next_day),
    )
    assert company.agenda.digest(slots) == before
    assert not company.agenda.live and not company.mail


def test_ordinary_exchange_is_not_a_required_review_even_on_the_same_record():
    company, slots, report, _ = plan(required=False)
    _, _, send, review, _ = slots
    row = Placement("meeting_resolution", review, send, report)
    counts = planned_handoff_overlap(company, slots, [row])
    assert counts.pop("planned") == counts.pop("cross_employee") == 1
    assert not any(counts.values())


def test_reject_missing_sender_and_nonchronological_editor():
    company, slots, report, _ = plan()
    _, peer, send, review, _ = slots
    with pytest.raises(ValueError, match="precedes"):
        planned_handoff_overlap(company, [review, send], [])
    row = Placement("meeting_resolution", peer, send, report)
    with pytest.raises(ValueError, match="precede"):
        planned_handoff_overlap(company, slots, [row])
    with pytest.raises(ValueError, match="Duplicate activity"):
        planned_handoff_overlap(company, [send, send, review], [])


def test_a_joint_subject_does_not_imply_access_to_the_other_departments_record():
    company = Company(
        "finance",
        [dict(id="from", department="accounting"), dict(id="to", department="risk")],
    )
    setup_materials(company)
    send = Slot("from", 1, "Monday", 0, "10:00", "Discuss settlement variance.", 0)
    review = Slot("to", 1, "Tuesday", 0, "11:00", "Review settlement variance.", 1)
    slots = [send, review]
    proposals = {}
    for slot in slots:
        project = company.people[slot.user]["project"]
        uid = next(
            k
            for k in company.department_resources[project]
            if company.assets[k].kind == "table"
        )
        company.assets[uid].content = "Settlement variance by counterparty"
        proposals[slot.key] = ((uid,), "to" if slot == send else None)
    company.agenda = Agenda(company, slots, proposals)
    item = company.agenda.items[send.key]
    assert item.dependency == "joint_subject"
    row = Placement("meeting_resolution", review, send, item.primary)
    results = planned_handoff_overlap(company, slots, [row])
    assert results["same_send_slot"] == results["cross_day"] == 1
    assert results["same_primary"] == results["same_primary_cross_day"] == 0
