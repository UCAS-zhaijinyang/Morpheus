"""Project contacts share one published edition across search and directory reads."""

from dataclasses import replace
from io import StringIO
import json

import pytest

from morpheus.enterprise.audit import Session
from morpheus.enterprise.batch import Buffer
from morpheus.enterprise.planning import Slot
from morpheus.enterprise.relations import ObservedRelations, matches_lookup
from morpheus.enterprise.services import Company
from morpheus.enterprise.tools import EnterpriseTools
from morpheus.enterprise.workspace import Workspace
from morpheus.planning import matrix
from morpheus.planning.agenda import Agenda
from morpheus.planning.workplace import setup_materials
from scripts.audit_entity_dependencies import audit_public


@pytest.fixture
def office():
    company = Company(
        "internet",
        [
            dict(id=user, department=department)
            for user, department in (
                ("engineer", "engineering"),
                ("reviewer", "quality assurance"),
                ("product", "product management"),
                ("support", "platform reliability"),
            )
        ],
    )
    setup_materials(company)
    matrix.install(company)
    uid = next(u for u in company.projects["X001"] if company.assets[u].kind == "file")
    writer = Slot("engineer", 1, "Monday", 0, "10:00", "Check the contacts.", 0)
    reader = Slot("reviewer", 1, "Tuesday", 0, "11:00", "Review the contacts.", 1)
    other = replace(reader, user="support")
    home = company.projects[company.people[other.user]["project"]][0]
    company.agenda = Agenda(
        company,
        [writer, reader, other],
        {
            writer.key: ((uid,), None),
            reader.key: ((uid,), None),
            other.key: ((home,), None),
        },
    )
    space = Workspace(company)
    editor = Session(company, company.agenda.start(writer), Buffer(0), "D0T0")
    contact = space.maintain(editor)
    assert contact and contact.entity["entity_type"] == "directory_entry"
    return space, reader, other, editor, contact


def open_tools(space, reader, editor):
    company = space.company
    session = Session(company, company.agenda.start(reader), editor.output, "D1T0")
    tools = EnterpriseTools(session, space)
    session.begin_decision(1)
    return tools


@pytest.mark.parametrize("first", ["tiny_rag_search", "lookup_directory"])
def test_one_contact_version_and_one_public_evidence_link(office, first, tmp_path):
    space, reader, _, editor, contact = office
    uid = contact.data["resource"]
    tools = open_tools(space, reader, editor)
    assert tools.related_sources == {uid: ["tiny_rag_search"]}
    assert "lookup_directory" in tools.registry
    calls = {"tiny_rag_search": {"query": uid}, "lookup_directory": {"resource": uid}}
    start = tools.invoke(first, calls.pop(first))
    assert start["records"] == [contact.public()]
    service, args = calls.popitem()
    assert tools.invoke(service, args) == {
        "records": [],
        "previous_reads": start["read_refs"],
    }
    assert len(tools.session.reads) == space.publication_count == 1
    public = tmp_path / "public"
    public.mkdir()
    with (public / "events.jsonl").open("w") as stream:
        for event in [*editor.events, *tools.session.events]:
            print(json.dumps(event), file=stream)
    evidence = StringIO()
    summary = audit_public(tmp_path, observed_evidence=evidence)[
        "observed_cross_employee"
    ]
    assert summary["returns"]["total"] == 1
    assert summary["invocations"]["total"] == 0
    edge = json.loads(evidence.getvalue())
    assert edge["publication"] == contact.publication
    assert edge["author"] == editor.slot.user and edge["employee_id"] == reader.user
    assert edge["read_ref"] == start["read_refs"][0] and edge["service"] == first
    assert edge["entity_id"] == contact.entity["entity_id"]


def test_rag_respects_contact_visibility_and_expiry(office):
    space, reader, other, editor, contact = office
    uid = contact.data["resource"]
    tools = open_tools(space, reader, editor)
    assert (
        contact.public()
        in tools.invoke("tiny_rag_search", {"query": "engineer"})["records"]
    )
    space.company.assets[uid].readers.append(other.user)
    for slot in (other, replace(reader, ordinal=contact.data["valid_workdays"])):
        actions = open_tools(space, slot, editor)
        assert not actions.invoke("tiny_rag_search", {"query": uid})["records"]
        assert not actions.invoke("lookup_directory", {"resource": uid})["records"]
        assert not actions.session.reads
    space.company.assets[uid].deleted = True
    assert not tools.invoke("tiny_rag_search", {"query": uid})["records"]


def test_alias_excluded_from_knowledge_but_mail_still_resolves(office):
    space, reader, _, editor, contact = office
    uid = contact.data["resource"]
    alias = space.publish(
        editor,
        reader,
        "binding",
        ("send_mail", dict(resource=uid, recipient="product")),
    )
    tools = open_tools(space, reader, editor)
    assert tools.invoke("tiny_rag_search", {"query": uid})["records"] == [
        contact.public()
    ]
    assert not matches_lookup(
        "tiny_rag_search", {"query": uid}, {"entity": alias.entity, "data": alias.data}
    )
    lookup = tools.invoke("lookup_directory", {})
    assert lookup["records"] == [alias.public()] and "product" in lookup["members"]
    assert not space.company.mail["product"]
    tools.session.begin_decision(2)
    receipt = tools.invoke(
        "send_mail",
        dict(
            resource=uid, recipient="project-contact", text="Please verify the scope."
        ),
    )
    assert receipt["recipient"] == "product" and receipt["changed"]
    observer = ObservedRelations()
    observer.observe(editor.events)
    uses = [
        e
        for e in observer.observe(tools.session.events)
        if e["evidence"] == "contact_resolution"
    ]
    assert [edge["publication"] for edge in uses] == [alias.publication]


def test_contact_revision_is_shared_and_obsolete_version_is_not_returned(office):
    space, reader, _, editor, contact = office
    uid = contact.data["resource"]
    tools = open_tools(space, reader, editor)
    first = tools.invoke("tiny_rag_search", {"query": uid})
    assert first["records"] == [contact.public()]
    replacement = space.publish(
        editor,
        reader,
        "directory",
        ("send_mail", dict(resource=uid, recipient="product")),
    )
    assert replacement.entity["entity_id"] == contact.entity["entity_id"]
    assert replacement.entity["revision"] == contact.entity["revision"] + 1
    current = tools.invoke("tiny_rag_search", {"query": uid})
    assert current["records"] == [replacement.public()]
    assert tools.invoke("lookup_directory", {"resource": uid}) == {
        "records": [],
        "previous_reads": current["read_refs"],
    }


def test_older_calendars_keep_directory_out_of_search(office):
    space, reader, _, editor, contact = office
    space.company.matrix_version = matrix.LEGACY_VERSION
    tools = open_tools(space, reader, editor)
    uid = contact.data["resource"]
    assert tools.related_sources == {uid: ["lookup_directory"]}
    assert not tools.invoke("tiny_rag_search", {"query": uid})["records"]
    assert tools.invoke("lookup_directory", {"resource": uid})["records"] == [
        contact.public()
    ]
