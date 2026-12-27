"""A shared project has one record clock, scoped by membership and actual work."""

from dataclasses import replace

import pytest

from morpheus.enterprise.audit import Session
from morpheus.enterprise.batch import Buffer
from morpheus.enterprise.history import ComponentHistory
from morpheus.enterprise.planning import Slot
from morpheus.enterprise.services import Company
from morpheus.enterprise.workspace import Workspace
from morpheus.planning.agenda import Agenda
from morpheus.planning.entities import supporting_record
from scripts.audit_entity_dependencies import read_plan


@pytest.fixture
def office():
    company = Company(
        "internet",
        [
            dict(id="lead", department="quality", head="lead", role="manager"),
            dict(id="neighbor", department="quality", head="lead", role="associate"),
            dict(
                id="ops", department="operations", head="ops", role="operations manager"
            ),
            dict(id="reader", department="operations", head="ops", role="associate"),
        ],
    )
    team = ["lead", "ops", "reader"]
    company.portfolio = dict(
        projects={
            "X001": dict(
                members=team, title="Project", stages=["Review"], deliverable="Report"
            )
        },
        employees={
            u: dict(
                projects=["X001"] if u in team else [],
                assignments={"X001": dict(role="contributor")} if u in team else {},
            )
            for u in company.people
        },
    )
    company.members["X001"] = team
    for kind, content in (
        ("report", "Project context"),
        ("article", "Review shared evidence"),
        ("table", "area,previous,current\nreview,10,11"),
    ):
        company.add_project_resource(
            "X001",
            dict(
                title="Shared material",
                kind=kind,
                content=content,
                classification="internal",
            ),
        )
    report, article, table = company.department_resources["X001"]
    slots = [
        Slot(user, 1, day, 0, time, "Review the shared material.", ordinal)
        for user, day, ordinal, time in (
            ("lead", "Monday", 0, "10:00"),
            ("ops", "Monday", 0, "10:00"),
            ("ops", "Tuesday", 1, "11:00"),
            ("reader", "Tuesday", 1, "13:00"),
            ("ops", "Wednesday", 2, "12:00"),
        )
    ]
    company.agenda = Agenda(
        company, slots, {s.key: ((report, article, table), None) for s in slots}
    )
    return Workspace(company), slots, report, article, table


def test_cross_department_editions_are_audited_without_assuming_publication(office):
    space, slots, report, _, _ = office
    company = space.company
    lead, _, ops, reader, _ = slots
    record = supporting_record(company, report)
    assert record["maintainers"] == ["lead", "ops"]
    assert company.people["lead"]["project"] != company.people["ops"]["project"]
    assert "/X001/" in record["entity_id"]
    assert {space.identity(s.user, "recap", "read_file", report) for s in slots} == {
        record["entity_id"]
    }
    assert not space.visible(reader, ("recap",))
    plan = list(company.agenda.entities.rows(slots))
    roster, scheduled, _ = read_plan(plan, company.industry)
    assert list(scheduled) == [lead.key, ops.key]
    assert roster["memory", record["entity_id"], report] == record["maintainers"]
    history = ComponentHistory()
    publications = []
    log = Buffer(0)
    for i, sender in enumerate((lead, ops)):
        session = Session(company, company.agenda.start(sender), log, f"D{i}T0")
        edition = space.maintain(session)
        assert edition and edition.author == sender.user
        assert edition.data["audience"] == "X001"
        assert edition.entity["revision"] == i + 1
        publications.append(history.observe(session.events[-1], i))
        assert not space.maintain(session)
    assert [row["editor"] for row in publications] == ["lead", "ops"]
    assert publications[1]["previous_publication"] == publications[0]["publication"]
    assert space.visible(reader, ("recap",)) == [edition]
    assert not space.visible(replace(reader, ordinal=5), ("recap",))
    assert list(company.agenda.entities.rows(slots)) == plan


def test_department_peers_cannot_read_or_publish_to_others_project(office):
    space, slots, report, article, table = office
    company = space.company
    lead, _, _, reader, _ = slots
    other = replace(reader, user="neighbor")
    company.agenda = None
    log = Buffer(0)
    author = Session(company, lead, log, "D0T0")
    record = space.publish(
        author, reader, "reference", ("query_table", {"resource": table})
    )
    assert record.data["audience"] == "X001"
    assert space.visible(reader, ("reference",), resource=table) == [record]
    # A general read grant to the table cannot expose this project's index.
    company.assets[table].readers.append(other.user)
    company.assets[article].stage = "company"
    assert all(
        company.access(other.user, company.assets[k]).view for k in (table, article)
    )
    for user in (other, reader):
        session = Session(company, user, log, f"D1T{user.user}")
        for uid in (article, table):
            hits = space.load(session, "tiny_rag_search", uid)["records"]
            assert bool(hits) == (user == reader)
    assert not space.visible(other, ("reference",), resource=table)
    with pytest.raises(ValueError, match="workspace write denied"):
        space.publish(author, other, "recap", ("read_file", {"resource": report}))
    company.members["X001"].remove(reader.user)
    company.assets[table].readers.append(reader.user)
    assert not space.visible(reader, ("reference",), resource=table)
    assert not space.visible(reader, ("reference",), query=table)


@pytest.mark.parametrize(
    "bad", [[], ["ops", "lead"], ["lead", "lead"], ["lead", "neighbor"]]
)
def test_roster_audit_rejects_invalid_or_unassigned_contributor(office, bad):
    space, slots, *_ = office
    rows = list(space.company.agenda.entities.rows(slots))
    shared = next(row for row in rows if row.get("maintainers"))
    shared["maintainers"] = bad
    with pytest.raises(ValueError, match="responsibility|maintenance slot"):
        read_plan(rows, space.company.industry)


def test_maintenance_does_not_survive_a_project_departure(office):
    space, slots, report, *_ = office
    c = space.company
    writer = slots[2]
    c.members["X001"].remove(writer.user)
    c.assets[report].readers.append(writer.user)
    session = Session(c, c.agenda.start(writer), Buffer(0), "D1T0")
    assert space.maintain(session) is None
    assert not space.current and not space.publication_count


def test_explicit_project_lookup_keeps_its_source_outside_the_current_assignment(
    office,
):
    from morpheus.enterprise.relations import ObservedRelations
    from morpheus.enterprise.tools import EnterpriseTools
    from scripts.audit_collaboration import PublicationHistory

    space, slots, _, _, table = office
    c = space.company
    writer, reader = slots[0], slots[3]
    home = c.people[reader.user]["project"]
    local = c.projects[home][0]
    c.agenda = Agenda(
        c,
        (writer, reader),
        {writer.key: ((table,), None), reader.key: ((local,), None)},
    )
    log = Buffer(0)
    editor = Session(c, c.agenda.start(writer), log, "D0T0")
    edition = space.publish(
        editor, reader, "reference", ("query_table", {"resource": table})
    )
    session = Session(c, c.agenda.start(reader), log, "D1T0")
    assert session.events[0]["data"]["project"] == home
    assert not space.visible(reader, ("reference",))
    tools = EnterpriseTools(session, space)
    session.begin_decision(1)
    result = tools.invoke("tiny_rag_search", {"query": table})
    assert result["records"] == [edition.public()]
    graph = ObservedRelations()
    graph.observe(editor.events)
    linked = [e for e in graph.observe(session.events) if e.get("publication")]
    assert [(e["author"], e["publication"]) for e in linked] == [
        (writer.user, edition.publication)
    ]
    history = PublicationHistory()
    history.observe(editor.events[-1], editor.events[0], 0)
    read = next(e for e in session.events if e["action"] == "read")
    assert history.observe(read, session.events[0], 1).writer == writer.user
    session.events[0]["data"]["workspaces"] = [home]
    with pytest.raises(ValueError, match="Unjoined project"):
        history.observe(read, session.events[0], 1)


@pytest.mark.parametrize("second_publication", [False, True])
def test_audit_separates_scheduled_editors_from_actual_publications(
    office, tmp_path, second_publication
):
    import json
    from morpheus.enterprise.audit import Output
    from scripts.audit_entity_dependencies import audit

    space, slots, *_ = office
    c = space.company
    with Output(tmp_path, True) as output:
        (tmp_path / "private/entity_plan.jsonl").write_bytes(
            b"".join(c.agenda.entity_lines(slots))
        )
        for i, slot in enumerate(slots):
            session = Session(c, c.agenda.start(slot), output, f"D{slot.ordinal}T{i}")
            if slot.user == "lead" or second_publication:
                space.maintain(session)
            output.record(session)
    meta = dict(
        industry=c.industry,
        status="completed",
        recording="full",
        schedule_mode="matrix",
        entity_plan_digest=c.agenda.entity_digest(slots),
        employees=3,
        person_days=5,
        activities=len(slots),
        events=output.counter,
        agent_backend="symbolic",
        work_context="matrix",
    )
    (tmp_path / "manifest.json").write_text(json.dumps(meta))
    summary = audit(tmp_path)["summary"]
    assert summary["shared_roster_records"] == 1
    assert summary["scheduled_multi_editor_records"] == 1
    assert summary["published_multi_editor_records"] == int(second_publication)
    assert summary["maintenance_missing"] == int(not second_publication)


def test_core_plan_trims_only_optional_unmaintained_stubs(office):
    from morpheus.planning import matrix

    space, slots, report, article, table = office
    company = space.company
    reader = slots[3]
    # Each activity is assigned to a reader outside the designated editors.
    current = replace(reader, activity="Compare with the previous review.")
    assigned = supporting_record(company, table)["maintainers"]
    user = next(u for u in company.members["X001"] if u not in assigned)
    later = replace(reader, user=user, time="15:00", index=1)
    draft = {current.key: ((report,), None), later.key: ((table, article), None)}
    rows = [current, later]
    plan = Agenda(company, rows, draft).entities
    roster, scheduled, needs = read_plan(list(plan.rows(rows)), company.industry)
    assert not scheduled
    assert plan.inventory == dict(
        auxiliary_before=2,
        auxiliary_after=1,
        omitted_placeholders=1,
        scheduled_records=0,
        required_without_scheduled_maintenance=1,
    )
    assert {k[0] for k in roster} == {"resource", "memory"}
    assert any(
        x.get("medium") == "recap" and x["dependency"] == "necessary"
        for x in needs[current.key]
    )
    assert {
        x["resource"] for x in needs[later.key] if x["entity_type"] == "resource"
    } == {article, table}
    assert table not in plan.catalog and report in plan.catalog
    assert (
        table in company.assets
        and company.access(reader.user, company.assets[table]).view
    )
    company.matrix_version = matrix.LEGACY_VERSION
    old = Agenda(company, rows, draft).entities
    assert old.inventory == {} and table in old.catalog
    assert any(x.get("medium") == "reference" for x in old.requirements[later.key])
