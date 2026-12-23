"""Ordinary employee records retain their revision history across business operations."""

import pytest

from morpheus.enterprise.audit import Session
from morpheus.enterprise.batch import Buffer
from morpheus.enterprise.planning import Slot
from morpheus.enterprise.relations import ObservedRelations
from morpheus.enterprise.services import Company
from morpheus.enterprise.tools import EnterpriseTools
from morpheus.enterprise.workspace import Workspace
from morpheus.planning.agenda import Agenda


def office(industry="internet"):
    company = Company(
        industry,
        [
            dict(id=user, department="research", head="chair", role=role)
            for user, role in (
                ("chair", "director"),
                ("steward", "project manager"),
                ("editor", "associate"),
                ("reader", "reviewer"),
            )
        ],
    )
    project = company.people["chair"]["project"]
    for text in ("First quarter", "Second quarter"):
        company.add_project_resource(
            project,
            dict(
                title="Quarterly summary",
                kind="report",
                classification="internal",
                content=text,
            ),
        )
    ids = tuple(company.department_resources[project])
    slots = [
        Slot(user, 1, day, 0, time, "Review the previous project record.", ordinal)
        for ordinal, day, time, user in (
            (0, "Monday", "10:00", "steward"),
            (0, "Monday", "11:00", "reader"),
            (1, "Tuesday", "10:00", "editor"),
            (1, "Tuesday", "11:00", "reader"),
            (2, "Wednesday", "10:00", "chair"),
            (3, "Thursday", "10:00", "chair"),
            (3, "Thursday", "11:00", "reader"),
        )
    ]
    company.agenda = Agenda(company, slots, {s.key: (ids, None) for s in slots})
    output = Buffer(0)

    def session(i):
        s = slots[i]
        return Session(company, company.agenda.start(s), output, f"D{s.ordinal}T{i}")

    return Workspace(company), slots, session, ids


def recall(space, session, graph):
    tools = EnterpriseTools(session, space)
    session.begin_decision(1)
    records = tools.invoke("recall_agent_memory", {})["records"]
    reads = [e for e in graph.observe(session.events) if e["relation"] == "READS"]
    return records, reads


def test_planned_recap_follows_the_latest_actual_editor_across_operations():
    space, slots, session, (uid, _) = office()
    graph = ObservedRelations()
    agenda = space.company.agenda
    original = session(0)
    first = space.maintain(original)
    (planned,) = [
        r for r in agenda.requirements(slots[1]) if r.get("medium") == "recap"
    ]
    assert first.entity["entity_id"] == planned["entity_id"]
    assert first.data["topic"] == "read_file"
    graph.observe(original.events)
    records, (before,) = recall(space, session(1), graph)
    assert records == [first.public()]

    editor = session(2)
    revised = space.publish(
        editor,
        slots[3],
        "recap",
        ("share_file", dict(resource=uid, recipient="reader")),
    )
    assert revised.entity == dict(first.entity, revision=2)
    assert revised.data["topic"] == "share_file"
    assert revised.data["resource_revision"] == first.data["resource_revision"]
    (opened,) = [e for e in editor.events if e["action"] == "open"]
    assert opened["entity"] == first.entity and opened["data"] == first.data
    graph.observe(editor.events)
    records, (after,) = recall(space, session(3), graph)
    assert records == [revised.public()]
    assert before["entity_id"] == after["entity_id"] == planned["entity_id"]
    assert (before["author"], before["revision"], before["publication"]) == (
        "steward",
        1,
        first.publication,
    )
    assert (after["author"], after["revision"], after["publication"]) == (
        "editor",
        2,
        revised.publication,
    )
    assert before["source_trace"] == original.trace
    assert after["source_trace"] == editor.trace
    assert planned["maintainer"] == "steward"
    assert not any(space.company.mail.values())


def test_same_named_reports_and_distinct_media_keep_separate_histories():
    space, slots, session, (one, two) = office()
    writer = session(0)
    original = space.maintain(writer)
    second = space.publish(writer, slots[1], "recap", ("read_file", {"resource": two}))
    other = space.publish(writer, slots[1], "minutes", ("read_file", {"resource": one}))
    editions = [original, second, other]
    assert len({e.entity["entity_id"] for e in editions}) == 3
    assert all(e.entity["revision"] == 1 for e in editions)
    assert set(e.data["resource"] for e in space.visible(slots[1], ["recap"])) == {
        one,
        two,
    }


@pytest.mark.parametrize("medium", ["preference", "bookmark"])
def test_personal_records_remain_private_even_when_users_share_the_same_report(medium):
    space, slots, session, (uid, _) = office()
    initial = space.publish(
        session(0), slots[0], medium, ("read_file", {"resource": uid})
    )
    assert space.visible(slots[0], [medium]) == [initial]
    assert not space.visible(slots[1], [medium], query=uid)
    assert not space.visible(slots[2], [medium], query=uid)
    other = space.publish(
        session(2), slots[2], medium, ("read_file", {"resource": uid})
    )
    assert other.entity["entity_id"] != initial.entity["entity_id"]
    assert other.entity["revision"] == 1
    assert not space.visible(slots[3], [medium], query=uid)
    with pytest.raises(ValueError, match="workspace write denied"):
        space.publish(session(4), slots[2], medium, ("read_file", {"resource": uid}))


def test_addressed_note_is_never_exposed_to_other_project_members():
    space, slots, session, (uid, _) = office()
    writer = session(0)
    addressed = space.publish(
        writer, slots[1], "recap", ("edit_file", {"resource": uid})
    )
    assert addressed.data["audience_type"] == "employee"
    assert addressed.data["audience"] == slots[1].user
    assert not space.visible(slots[2], ["recap"], query=uid)
    editor = session(2)
    space.publish(editor, slots[4], "recap", ("read_file", {"resource": uid}))
    (opened,) = [e for e in editor.events if e["action"] == "open"]
    assert opened["data"] != addressed.data
    assert addressed not in space.visible(slots[4], ["recap"], query=uid)


def test_shared_then_addressed_then_shared_links_the_edition_each_reader_received():
    space, slots, session, (uid, _) = office()
    graph = ObservedRelations()
    steward = session(0)
    first = space.maintain(steward)
    graph.observe(steward.events)
    editor = session(2)
    targeted = space.publish(
        editor, slots[3], "recap", ("edit_file", {"resource": uid})
    )
    assert targeted.entity == dict(first.entity, revision=2)
    (opened,) = [e for e in editor.events if e["action"] == "open"]
    assert opened["entity"] == first.entity and opened["data"] == {}
    graph.observe(editor.events)

    def verify_read(i, expected, source):
        records, (edge,) = recall(space, session(i), graph)
        assert records == [expected.public()]
        assert edge["entity_id"] == first.entity["entity_id"]
        assert edge["revision"] == expected.entity["revision"]
        assert edge["author"] == source.slot.user
        assert edge["source_trace"] == source.trace
        assert edge["publication"] == expected.publication

    verify_read(3, targeted, editor)
    verify_read(4, first, steward)
    chair = session(5)
    shared = space.publish(chair, slots[6], "recap", ("read_file", {"resource": uid}))
    (opened,) = [e for e in chair.events if e["action"] == "open"]
    assert opened["entity"] == targeted.entity and opened["data"] == {}
    assert shared.entity == dict(first.entity, revision=3)
    graph.observe(chair.events)
    verify_read(6, shared, chair)


def test_planned_dependency_cannot_restore_lost_read_access():
    space, slots, session, (uid, _) = office()
    company = space.company
    asset = company.assets[uid]
    writer = session(0)
    note = space.maintain(writer)
    graph = ObservedRelations()
    graph.observe(writer.events)
    # Removing a grant withdraws editing, but a project member can still read.
    for operation in ("grant_access", "revoke_access"):
        receipt, _ = company.execute(
            "chair", operation, dict(resource=uid, recipient="reader"), operation
        )
        assert receipt["status"] == "ok" and receipt["changed"]
    permission = company.access("reader", asset)
    assert permission.view and not permission.write
    records, (edge,) = recall(space, session(1), graph)
    assert records == [note.public()] and edge["publication"] == note.publication

    # A departed member has no view grant even if an old agenda still names the note.
    company.members[asset.project].remove("reader")
    assert not company.access("reader", asset).view
    assert any(
        r["entity_id"] == note.entity["entity_id"]
        for r in company.agenda.requirements(slots[3])
    )
    assert not space.visible(slots[3], ["recap"], query=uid)
    assert recall(space, session(3), graph) == ([], [])


def test_records_for_distinct_assets_stay_independent_without_an_agenda():
    space, slots, _, (one, two) = office()
    space.company.agenda = None
    writer = Session(space.company, slots[0], Buffer(0), "D0T0")
    first, other, latest = [
        space.publish(writer, slots[1], "recap", ("read_file", {"resource": uid}))
        for uid in (one, two, one)
    ]
    assert first.entity["entity_id"] != other.entity["entity_id"]
    assert first.entity["revision"] == other.entity["revision"] == 1
    assert latest.entity == dict(first.entity, revision=2)
    assert {
        e.data["resource"]: e.entity
        for e in space.visible(slots[1], ["recap"], query="summary")
    } == {one: latest.entity, two: other.entity}


def test_equal_local_record_ids_from_different_organizations_are_distinct(monkeypatch):
    # Simulate two independently imported inventories with identical local keys.
    monkeypatch.setattr(Company, "_next_id", lambda self: f"R{len(self.assets):09d}")
    a, _, first, ids = office("internet")
    b, _, second, other_ids = office("finance")
    assert ids == other_ids
    left = a.maintain(first(0))
    right = b.maintain(second(0))
    assert left.data["resource"] == right.data["resource"]
    assert left.data["audience"] == right.data["audience"]
    assert left.entity["entity_id"] != right.entity["entity_id"]


def test_general_read_aliases_share_identity_but_tool_definitions_are_operation_specific():
    space, slots, _, (uid, _) = office()
    reader = slots[1].user
    assert space.identity(reader, "recap", "read_file", uid) == space.identity(
        reader, "recap", "read_resource", uid
    )
    assert space.identity(reader, "description", "read_file", uid) != space.identity(
        reader, "description", "share_file", uid
    )
    assert space.identity(reader, "binding", "send_mail", uid) != space.identity(
        reader, "description", "send_mail", uid
    )


def test_speculative_edits_do_not_change_live_revisions_or_reader_views():
    from morpheus.enterprise.batch import snapshot

    space, slots, session, (uid, _) = office()
    first = space.maintain(session(0))
    company, copy = snapshot(space.company, space)
    trial = Session(company, company.agenda.start(slots[2]), Buffer(8), "D1T2")
    revised = copy.publish(trial, slots[3], "recap", ("edit_file", {"resource": uid}))
    assert copy.visible(slots[3], ["recap"]) == [revised]
    assert space.visible(slots[3], ["recap"]) == [first]
    assert space.publication_count == 1 and copy.publication_count == 2
    real = space.publish(
        session(2), slots[3], "recap", ("read_file", {"resource": uid})
    )
    assert real.entity == revised.entity and real.data != revised.data
    assert copy.visible(slots[3], ["recap"]) == [revised]


def test_plan_and_observation_use_different_evidence():
    from morpheus.enterprise.planning import Placement
    from scripts.audit_entity_dependencies import RevisionAudit
    from scripts.check_enterprise import planned_entity_overlap

    space, slots, session, (uid, other) = office()
    agenda = space.company.agenda
    digest = agenda.entity_digest(slots)
    placements = [
        Placement("project_recap", slots[3], slots[2], uid),
        Placement("project_recap", slots[3], slots[2], other),
        Placement("meeting_resolution", slots[3], slots[2], uid),
    ]
    check = planned_entity_overlap(space.company, placements)
    assert check["same_resource"] == 2
    assert check["same_resource_and_medium"] == check["same_entity"] == 1
    assert not check["independent_same_editor_slot_and_entity"]
    assert not space.current and agenda.entity_digest(slots) == digest
    graph, revisions = ObservedRelations(), RevisionAudit()
    author, editor = session(0), session(2)
    first = space.maintain(author)
    revisions.observe(author.events, graph.observe(author.events))
    revised = space.publish(editor, slots[3], "recap", ("edit_file", {"resource": uid}))
    revisions.observe(editor.events, graph.observe(editor.events))
    assert (
        revisions.counts["different_topic"]
        == revisions.counts["different_audience"]
        == 1
    )
    assert not revisions.counts["cross_employee_uses"]
    reviewer = session(3)
    records, reads = recall(space, reviewer, graph)
    assert records == [revised.public()]
    revisions.observe(reviewer.events, reads + reads)
    assert revisions.counts["cross_employee_uses"] == 1
    assert revisions.counts["distinct_versions_used"] == 1
    peer = session(4)
    records, reads = recall(space, peer, graph)
    assert records == [first.public()]
    revisions.observe(peer.events, reads)
    assert revisions.counts["cross_employee_uses"] == 1


def test_revision_audit_rejects_asset_switch_or_missing_global_edition():
    from copy import deepcopy
    from scripts.audit_entity_dependencies import RevisionAudit

    space, slots, session, (one, other) = office()
    writer = session(0)
    space.maintain(writer)
    revised = session(2)
    space.publish(revised, slots[3], "recap", ("read_file", {"resource": one}))
    audit = RevisionAudit()
    audit.observe(writer.events, [])
    wrong = deepcopy(revised.events)
    wrong[-1]["data"]["resource"] = other
    with pytest.raises(ValueError, match="business object"):
        audit.observe(wrong, [])
    skipped = deepcopy(revised.events)
    skipped[-1]["entity"]["revision"] += 1
    with pytest.raises(ValueError, match="sequence"):
        audit.observe(skipped, [])
