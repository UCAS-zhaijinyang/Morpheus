"""Business responsibilities are independent of mail, publication and consumption."""

from dataclasses import replace

import pytest

from morpheus.enterprise.audit import Session
from morpheus.enterprise.batch import Buffer
from morpheus.enterprise.planning import Slot
from morpheus.enterprise.relations import ObservedRelations
from morpheus.enterprise.services import Company
from morpheus.enterprise.tools import EnterpriseTools
from morpheus.enterprise.workspace import Workspace
from morpheus.planning.agenda import Agenda


def office(kind="config", *, question="Review the current project record."):
    role = {
        "table": "data analyst",
        "article": "quality reviewer",
        "report": "manager",
        "task": "operations coordinator",
        "file": "administrator",
        "config": "engineer",
    }[kind]
    company = Company(
        "internet",
        [
            dict(id=user, department="development", head="owner", role=position)
            for user, position in (
                ("owner", "director"),
                ("specialist", role),
                ("reader", "associate"),
            )
        ]
        + [dict(id="outsider", department="sales")],
    )
    project = company.people["reader"]["project"]
    primary, supporting = [
        uid for uid in company.projects[project] if company.assets[uid].kind == kind
    ][:2]
    if kind == "table":
        company.assets[primary].content = "month,requests\nJanuary,42"
    first = Slot("specialist", 1, "Monday", 0, "10:00", "Review the source.", 0)
    reader = Slot("reader", 1, "Tuesday", 0, "10:00", question, 1)
    again = replace(first, day="Wednesday", ordinal=2)
    renewal = replace(first, week=2, ordinal=5)
    slots = (first, reader, again, renewal)
    company.agenda = Agenda(
        company,
        slots,
        {s.key: ((primary, supporting), None) for s in slots},
    )
    assert company.agenda.counts["handoffs"] == 0
    return Workspace(company), slots, primary, supporting


@pytest.mark.parametrize(
    "kind, component, dependency",
    [
        ("table", "rag", "optional"),
        ("article", "skill", "optional"),
        ("report", "memory", "optional"),
        ("task", "memory", "optional"),
        ("file", "directory_entry", "optional"),
        ("config", "tool", "environment"),
    ],
)
def test_weekly_responsibility_requires_a_real_publication(kind, component, dependency):
    space, slots, primary, secondary = office(kind)
    first, reader, again, renewal = slots
    c = space.company
    agenda = c.agenda
    digest = agenda.entity_digest(slots)
    needs = agenda.requirements(reader)
    assert [
        (n["resource"], n["dependency"])
        for n in needs
        if n["entity_type"] == "resource"
    ] == [(primary, "necessary"), (secondary, "optional")]
    (need,) = [n for n in needs if n.get("medium")]
    assert need["entity_type"] == component and need["dependency"] == dependency
    assert need["maintainer"] == first.user and need["resource"] == primary
    assert all("revision" not in n and "author" not in n for n in needs)
    records = list(agenda.entities.rows(slots))
    duties = [r for r in records if r.get("scope") == "scheduled"]
    assert [r["slot"] for r in duties] == [first.key, renewal.key]
    assert all(r["entity_id"] == need["entity_id"] for r in duties)
    assert not space.visible(reader, (need["medium"],))
    log = Buffer(0)
    author = Session(c, agenda.start(first), log, "D0T0")
    edition = space.maintain(author)
    assert edition.item is None and edition.case is None
    assert edition.entity["entity_id"] == need["entity_id"]
    assert edition.data["resource_revision"] == c.assets[primary].revision
    assert edition.entity["revision"] == 1 and edition.author == first.user
    assert space.visible(reader, (need["medium"],)) == [edition]
    assert not space.maintain(Session(c, agenda.start(reader), log, "D1T0"))
    assert not space.maintain(Session(c, agenda.start(again), log, "D2T0"))
    c.assets[primary].revision += 1
    next_edition = space.maintain(Session(c, agenda.start(renewal), log, "D5T0"))
    assert next_edition.entity["revision"] == 2
    assert next_edition.data["resource_revision"] == c.assets[primary].revision
    assert space.publication_count == 2 and agenda.entity_digest(slots) == digest
    assert not space.visible(reader, (need["medium"],))
    assert space.visible(replace(reader, ordinal=6), (need["medium"],)) == [
        next_edition
    ]


@pytest.mark.parametrize(
    "question", ["Review the prior owner.", "核对上次的项目负责人。"]
)
def test_only_an_explicit_history_question_needs_the_recap(question):
    space, (_, reader, *_), _, _ = office("task", question=question)
    needs = space.company.agenda.requirements(reader)
    (history,) = [r for r in needs if r["entity_type"] == "memory"]
    assert history["dependency"] == "necessary"
    assert not space.visible(reader, ("recap",))


@pytest.mark.parametrize(
    "condition", ["deleted", "replaced", "lost_role", "no_columns"]
)
def test_unavailable_maintenance_has_no_implicit_fallback(condition):
    space, (first, _, again, _), uid, _ = office(
        "table" if condition == "no_columns" else "config"
    )
    c = space.company
    if condition == "no_columns":
        c.assets[uid].content = "No source headers available."
    elif condition == "lost_role":
        c.people[first.user]["maintainer"] = False
    else:
        c.assets[uid].deleted = True
        if condition == "replaced":
            c.replacements.add(uid)
            c.start_day()
            assert c.successors[uid] in c.agenda.resources_for(first)
    author = Session(c, c.agenda.start(first), Buffer(0), "D0T0")
    assert space.maintain(author) is None
    assert not space.current and space.publication_count == 0
    assert [e["action"] for e in author.events] == ["activity"]
    assert again.key not in c.agenda.entities.maintenance


def test_visible_note_still_needs_project_membership_live_source_and_valid_period():
    space, (first, reader, *_), uid, _ = office("report")
    c = space.company
    edition = space.maintain(Session(c, c.agenda.start(first), Buffer(0), "D0T0"))
    assert space.visible(reader, ("recap",)) == [edition]
    for ordinal in (-1, edition.data["valid_workdays"]):
        assert not space.visible(replace(reader, ordinal=ordinal), ("recap",))
    project = c.people[reader.user]["project"]
    c.members[project].remove(reader.user)
    # Keep the same project ID, but remove any explicit grants and ownership too.
    asset = c.assets[uid]
    asset.owner = first.user
    asset.editors.clear()
    assert not c.access(reader.user, asset).view
    assert not space.visible(reader, ("recap",))
    c.members[project].append(reader.user)
    asset.deleted = True
    assert not space.visible(reader, ("recap",))


def test_maintained_service_description_requires_dispatch_for_the_right_config():
    space, (first, reader, *_), uid, other = office()
    c, log, graph = space.company, Buffer(0), ObservedRelations()
    author = Session(c, c.agenda.start(first), log, "D0T0")
    edition = space.maintain(author)
    graph.observe(author.events)
    session = Session(c, c.agenda.start(reader), log, "D1T0")
    registry = EnterpriseTools(session, space)
    assert edition.data["text"] in registry.registry["read_resource"]["description"]
    session.begin_decision(1)
    registry.invoke("read_resource", {"resource": other})
    session.begin_decision(2)
    registry.invoke("read_resource", {"resource": uid})
    edges = graph.observe(session.events)
    (used,) = [r for r in edges if r["entity_id"] == edition.entity["entity_id"]]
    assert used["relation"] == "INVOKES" and used["evidence"] == "tool_description"
    assert used["author"] == first.user and used["employee_id"] == reader.user
    assert used["publication"] == edition.publication and used["revision"] == 1
    calls = [e for e in session.events if e["action"] == "call"]
    assert used["call_ref"] == calls[1]["ref"]
    assert not any(c.mail.values())


def test_shared_article_does_not_grant_access_to_its_project_checklist():
    space, (first, reader, *_), uid, _ = office("article")
    c = space.company
    c.assets[uid].stage = "company"
    outside = replace(reader, user="outsider")
    slots = (first, reader, outside)
    c.agenda = Agenda(c, slots, {s.key: ((uid,), None) for s in slots})
    edition = space.maintain(Session(c, c.agenda.start(first), Buffer(0), "D0T0"))
    assert c.access(outside.user, c.assets[uid]).view
    assert space.visible(reader, ("checklist",)) == [edition]
    assert not space.visible(outside, ("checklist",))
    assert not any(
        r.get("medium") == "checklist" for r in c.agenda.requirements(outside)
    )


def test_supporting_material_alone_cannot_turn_a_reader_into_an_editor():
    space, (first, reader, *_), uid, other = office("task")
    c = space.company
    slots = (first, reader)
    c.agenda = Agenda(
        c, slots, {first.key: ((other, uid), None), reader.key: ((uid,), None)}
    )
    (need,) = [r for r in c.agenda.requirements(reader) if r.get("medium") == "recap"]
    assert need["maintainer"] == first.user and need["resource"] == uid
    actual = space.maintain(Session(c, c.agenda.start(first), Buffer(0), "D0T0"))
    assert actual.data["resource"] == other and need["entity_id"] not in space.current
    assert not space.visible(reader, ("recap",))


@pytest.mark.parametrize(
    "kind,fields", [("task", "owner and status"), ("report", "version and owner")]
)
def test_independent_review_requires_real_history_and_keeps_the_original_work(
    kind, fields
):
    space, slots, uid, _ = office(kind, question="Check the status and handover.")
    c = space.company
    first, reader, _, _ = slots
    following = replace(reader, day="Wednesday", ordinal=2)
    appointments = (first, reader, following)
    c.agenda = plan = Agenda(
        c, appointments, {s.key: ((uid,), None) for s in appointments}
    )
    assert plan.counts["independent_review_comparisons"] == 1
    (need,) = [n for n in plan.requirements(reader) if n.get("medium") == "recap"]
    assert need["review_of"] == first.key and need["dependency"] == "necessary"
    assert all("review_of" not in n for n in plan.requirements(following))
    assert not plan.items[reader.key].handoff
    prompt = plan.compile(appointments)[1].activity
    assert prompt.startswith(reader.activity) and fields in prompt
    assert "Monday's 10:00" in prompt and "missing" in prompt
    assert all(
        item not in prompt
        for item in (first.user, "recall_agent_memory", "review_of", uid)
    )
    author = Session(c, plan.start(first), Buffer(0), "D0T0")
    assert space.maintain(author)
    assert not space.maintain(author)
    assert space.publication_count == 1
    assert space.visible(reader, ("recap",))[0].author == first.user


@pytest.mark.parametrize("gap", [0, 4])
def test_no_comparison_to_same_day_or_expired_history(gap):
    space, (first, reader, *_), uid, _ = office("task")
    reader = replace(
        reader,
        day="Monday" if gap == 0 else "Friday",
        ordinal=gap,
        time="12:00",
        activity="Review the status.",
    )
    slots = (first, reader)
    plan = Agenda(space.company, slots, {s.key: ((uid,), None) for s in slots})
    assert not plan.entities.comparisons
    assert plan.items[reader.key].text == reader.activity
