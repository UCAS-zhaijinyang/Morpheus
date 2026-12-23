"""Only existing employee requests and material can inform calendar pairing."""

from morpheus.enterprise.planning import Slot
from morpheus.enterprise.services import Company
from morpheus.planning.agenda import Agenda
from morpheus.planning.workplace import setup_materials


def pair(*reviews, source="file", cross_project=False):
    company = Company(
        "internet",
        [
            dict(id="writer", department="product"),
            dict(id="reader", department="sales" if cross_project else "product"),
        ],
    )
    setup_materials(company)

    def material(user, kind):
        project = company.people[user]["project"]
        return next(
            uid
            for uid in company.department_resources[project]
            if company.assets[uid].kind == kind
        )

    sender = Slot("writer", 1, "Monday", 0, "10:00", "Review release coverage.", 0)
    slots = [sender]
    proposals = {sender.key: ((material("writer", source),), "reader")}
    for i, (time, topic, kind, reply) in enumerate(reviews):
        item = Slot("reader", 1, "Monday", i, time, topic, 0)
        slots.append(item)
        proposals[item.key] = ((material("reader", kind),), "writer" if reply else None)
    agenda = Agenda(company, slots, proposals)
    assert agenda.counts["handoffs"] == 1
    assert not agenda.receipts and not company.mail and company.state_revision == 0
    return agenda, [agenda.items[slot.key] for slot in slots]


def test_later_review_of_the_actual_file_precedes_unrelated_or_topic_only_slots():
    _, (send, unrelated, topic, material) = pair(
        ("10:40", "Check invoice totals.", "table", False),
        ("11:00", "Analyze release coverage.", "article", False),
        ("12:00", "Review pending decisions.", "file", False),
    )
    assert not unrelated.handoff and not topic.handoff
    assert send.handoff == material.handoff and send.resources == material.resources
    assert material.text.startswith("Review pending decisions.")


def test_fallback_reference_alone_does_not_outrank_a_shared_business_subject():
    _, (send, unrelated, related) = pair(
        ("10:40", "Review invoice totals.", "report", False),
        ("11:00", "Assess release coverage gaps.", "article", False),
        source="table",
    )
    assert send.resources[0] == unrelated.resources[0]
    assert not unrelated.handoff and related.handoff == send.handoff


def test_cross_project_topic_match_never_grants_access_or_inserts_an_attachment():
    agenda, (send, first, related) = pair(
        ("10:40", "Review release dates.", "file", False),
        ("11:00", "Assess release coverage.", "table", False),
        cross_project=True,
    )
    assert not first.handoff and related.handoff == send.handoff
    assert len(send.resources) == 2 and not set(send.resources) & set(related.resources)
    attachment = agenda.company.assets[send.resources[0]]
    assert attachment.kind == "report" and attachment.classification == "internal"
    assert not agenda.company.access("reader", attachment).view


def test_reciprocal_request_and_minimum_gap_remain_higher_priority():
    _, (send, early, reciprocal, material) = pair(
        ("10:39", "Review release coverage.", "file", True),
        ("10:40", "Review invoice totals.", "table", True),
        ("11:00", "Assess release coverage.", "file", False),
    )
    assert not early.handoff and not material.handoff
    assert reciprocal.handoff == send.handoff


def test_missing_collaboration_report_leaves_the_cross_project_request_open():
    company = Company(
        "internet",
        [
            dict(id="writer", department="product"),
            dict(id="reader", department="sales"),
        ],
    )
    sender = Slot("writer", 1, "Monday", 0, "10:00", "Review release coverage.", 0)
    reader = Slot("reader", 1, "Monday", 0, "11:00", "Review release coverage.", 0)
    proposals = {}
    for slot in (sender, reader):
        project = company.people[slot.user]["project"]
        uid = next(
            key
            for key in company.projects[project]
            if company.assets[key].classification == "restricted"
        )
        proposals[slot.key] = ((uid,), "reader" if slot == sender else None)
    agenda = Agenda(company, [sender, reader], proposals)
    assert not any(item.handoff for item in agenda.items.values())
    assert "outstanding questions" in agenda.items[sender.key].text
    assert not agenda.receipts and not company.mail


def test_named_topic_comes_from_the_named_clause_only():
    from morpheus.planning.agenda import discussion_subject

    activity = (
        "Sync with @alex, @dana and @lin on cluster postmortem items. "
        "Meet with @reader to review billing coverage and prepare a note."
    )
    for name in ("alex", "dana", "lin"):
        assert discussion_subject(activity, name) == "cluster postmortem items"
    assert discussion_subject(activity, "reader") == "billing coverage"
    assert not discussion_subject(activity, "dan")
    for phrase in (
        "access to private folders",
        "R451932510 monthly totals",
        "send_mail billing coverage",
        "grant privileged access",
        "the restricted draft",
    ):
        assert not discussion_subject("Check with @dana on " + phrase, "dana")


def test_discussion_is_learned_via_the_message_and_not_the_receipt():
    c = Company(
        "internet",
        [
            dict(id="a", department="engineering"),
            dict(id="b", department="platform reliability"),
        ],
    )
    setup_materials(c)
    slots = [
        Slot(
            "a",
            1,
            "Tuesday",
            0,
            "10:00",
            "Email @b to discuss cluster recovery estimates.",
            1,
        ),
        Slot("b", 1, "Tuesday", 0, "11:00", "Review the service report.", 1),
    ]
    agenda = Agenda(c, slots, {})
    send, review = agenda.compile(slots)
    assert "planned discussion concerns cluster recovery estimates" in send.activity
    assert "cluster recovery estimates" not in review.activity
    assert agenda.counts["named_discussion_handoffs"] == 1
    assert "point raised in the message" in review.activity
    assert "No matching delivery" in agenda.start(review).activity
    assert "delivery" not in agenda.context(review)
    assert not agenda.receipts and not c.mail


def test_required_review_reserves_the_slot_before_an_earlier_information_share():
    from dataclasses import replace
    import pytest
    from scripts.check_enterprise import planned_dependencies

    company = Company(
        "internet",
        [
            dict(id=uid, department="engineering", head="author")
            for uid in ("author", "reader", "other")
        ],
    )
    setup_materials(company)
    report = next(
        a
        for a in company.assets.values()
        if a.id in company.department_resources["P001"] and a.kind == "report"
    )
    early = Slot("other", 1, "Monday", 0, "10:00", "Share a copy.", 0)
    author = Slot(
        "author", 1, "Monday", 0, "10:20", f"Prepare an update to “{report.title}”.", 0
    )
    reader = Slot("reader", 1, "Monday", 0, "11:00", "Review the revised notes.", 0)
    slots = [early, author, reader]
    inputs = {s.key: ((report.id,), "reader" if s != reader else None) for s in slots}
    plan = company.agenda = Agenda(company, slots, inputs)
    assert not plan.items[early.key].handoff
    assert (
        plan.items[author.key].dependency
        == plan.items[reader.key].dependency
        == "shared_record"
    )
    assert planned_dependencies(company, slots) == dict(
        required=1,
        ordinary=0,
        shared_record=1,
        joint_subject=0,
        shared_evidence=0,
        cross_day=0,
    )
    assert not company.mail and not plan.receipts and report.revision == 1
    assert "independent work" in plan.start(reader).activity
    with pytest.raises(ValueError, match="precedes"):
        planned_dependencies(company, [reader, author])
    with pytest.raises(ValueError, match="participants or time"):
        planned_dependencies(company, [author, replace(reader, time="10:59")])
    plan.items[reader.key] = replace(plan.items[reader.key], dependency=None)
    with pytest.raises(ValueError, match="Unpaired"):
        planned_dependencies(company, slots)


def test_joint_review_needs_two_original_sources_and_a_named_question():
    from dataclasses import replace
    from scripts.check_enterprise import planned_dependencies

    c = Company(
        "finance",
        [dict(id="a", department="accounting"), dict(id="b", department="risk")],
    )
    setup_materials(c)

    def table(user):
        return next(
            c.assets[k]
            for k in c.department_resources[c.people[user]["project"]]
            if c.assets[k].kind == "table"
        )

    left, right = table("a"), table("b")
    left.content = "Settlement variance by bank"
    right.content = "Settlement variance by account"
    send = Slot(
        "a", 1, "Friday", 0, "17:00", "Check with @b on settlement variance.", 4
    )
    reader = Slot("b", 2, "Monday", 0, "10:00", "Review settlement variance.", 5)

    def compile_pair(a=send, b=reader):
        c.agenda = Agenda(
            c, [a, b], {a.key: ((left.id,), "b"), b.key: ((right.id,), None)}
        )
        return c.agenda.items[a.key], c.agenda.items[b.key]

    source, recipient = compile_pair()
    assert source.dependency == recipient.dependency == "joint_subject"
    assert planned_dependencies(c, [send, reader])["cross_day"] == 1
    assert source.primary == left.id and source.resources[0] != left.id
    assert left.id not in recipient.resources and not c.access("b", left).view
    assert "pending" in c.agenda.start(reader).activity
    assert not c.mail and c.state_revision == 0
    assert (
        compile_pair(a=replace(send, activity="Discuss settlement variance."))[
            0
        ].dependency
        == "joint_subject"
    )
    assert not compile_pair(a=replace(send, activity="Discuss staffing costs."))[
        0
    ].dependency
    assert not compile_pair(b=replace(reader, activity="Review settlement dates."))[
        0
    ].dependency
    assert not compile_pair(b=replace(reader, activity="File settlement variance."))[
        0
    ].dependency
    right.content = "Unrelated ledger totals"
    assert not compile_pair()[0].dependency
    right.content = "Settlement variance"
    left.classification = "restricted"
    ordinary, _ = compile_pair()
    assert ordinary.handoff and not ordinary.dependency


def test_only_an_authorized_local_revision_is_reiterated_on_missing_delivery():
    from dataclasses import replace

    c = Company(
        "internet", [dict(id="a", department="dev"), dict(id="b", department="sales")]
    )
    setup_materials(c)

    def report(user):
        return next(
            c.assets[k]
            for k in c.department_resources[c.people[user]["project"]]
            if c.assets[k].kind == "report"
        )

    left, right = report("a"), report("b")
    left.content = right.content = "Intake volume comparison."
    send = Slot("a", 1, "Monday", 0, "10:00", "Discuss intake volume comparison.", 0)
    read = Slot(
        "b",
        1,
        "Monday",
        0,
        "11:00",
        f"Prepare an update to “{right.title}”. Review intake volume comparison.",
        0,
    )
    draft = {send.key: ((left.id,), "b"), read.key: ((right.id,), None)}
    plan = Agenda(c, [send, read], draft)
    assert plan.items[read.key].dependency == "joint_subject"
    assert "Save the local observations" in plan.start(read).activity
    review = replace(read, activity="Review intake volume comparison.")
    plan = Agenda(c, [send, review], draft)
    assert plan.items[review.key].dependency == "joint_subject"
    assert "Save the local observations" not in plan.start(review).activity
    assert not plan.receipts and not c.mail and right.revision == 1
