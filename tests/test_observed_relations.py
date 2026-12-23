"""Cross-employee provenance reconstructed without labels or a workspace handle."""

from copy import deepcopy

import pytest

from morpheus.enterprise.audit import Session, tag
from morpheus.enterprise.batch import Buffer
from morpheus.enterprise.planning import Slot
from morpheus.enterprise.relations import ObservedRelations
from morpheus.enterprise.services import Company
from morpheus.enterprise.tools import EnterpriseTools
from morpheus.enterprise.workspace import Workspace
from morpheus.planning.agenda import Agenda


def office(kind="article"):
    c = Company(
        "internet",
        [
            dict(id=u, role="engineer", department="app", head="lead")
            for u in ("lead", "editor", "analyst")
        ],
    )
    project = c.people["lead"]["project"]
    for n in range(2):
        c.add_project_resource(
            project,
            dict(
                title=f"Release notes batch {n}",
                kind=kind,
                classification="internal",
                content=f"Baseline {n}",
            ),
        )
    ids = tuple(c.department_resources[project])
    tasks = [
        Slot("editor", 1, "Monday", 0, "10:00", "Review and update documents.", 0),
        Slot(
            "analyst",
            1,
            "Tuesday",
            0,
            "11:00",
            "Review and email the release document.",
            1,
        ),
        Slot(
            "lead",
            1,
            "Wednesday",
            0,
            "15:00",
            "Review and email the release document.",
            2,
        ),
    ]
    c.agenda = Agenda(c, tasks, {s.key: (ids, None) for s in tasks})
    log = Buffer(0)
    space = Workspace(c)

    def session(pos):
        return Session(c, c.agenda.start(tasks[pos]), log, f"D{pos}T0")

    return session, space, tasks, ids


def invoke(session, workspace, *steps):
    tools = EnterpriseTools(session, workspace)
    for i, (name, args) in enumerate(steps, 1):
        session.begin_decision(i)
        tools.invoke(name, args)
    return session.events


def select(edges, relation, **fields):
    return [
        e
        for e in edges
        if e["relation"] == relation and all(e.get(k) == v for k, v in fields.items())
    ]


@pytest.mark.parametrize(
    "service", ["tiny_rag_search", "read_resource", "read_file", "bash"]
)
def test_persisted_article_links_only_the_matching_version_across_workdays(service):
    session, space, _, (uid, other) = office()
    events = invoke(
        session(0),
        space,
        ("edit_file", {"resource": uid, "text": "Release review moved to Friday."}),
    )
    graph = ObservedRelations()
    (changed,) = select(graph.observe(events), "EDITS")
    assert changed["revision"] == changed["resource_revision"] == 2
    assert changed["event_ref"] == changed["result_ref"]
    args = (
        {"query": uid}
        if service == "tiny_rag_search"
        else {"command": "cat " + uid}
        if service == "bash"
        else {"resource": uid}
    )
    log = invoke(
        session(1),
        space,
        (service, args),
        (service, args),
        ("read_resource", {"resource": other}),
    )
    edges = graph.observe(log)
    (read,) = select(edges, "READS", entity_type="resource", entity_id=uid)
    assert (read["employee_id"], read["author"], read["source_trace"]) == (
        "analyst",
        "editor",
        "D0T0",
    )
    assert read["publication"] == changed["event_ref"] and read["revision"] == 2
    (initial,) = select(edges, "READS", resource=other)
    assert initial["revision"] == 1 and initial["author"] is None
    assert len(select(edges, "INVOKES", status="already_returned")) == 1
    assert not select(edges, "PRODUCES")
    (orphan,) = select(ObservedRelations().observe(log), "READS", entity_id=uid)
    assert orphan["author"] is orphan["publication"] is None


@pytest.mark.parametrize("kind", ["task", "config", "table"])
@pytest.mark.parametrize("method", ["bash", "read_resource"])
def test_only_live_content_or_state_counts_as_a_resource_read(kind, method):
    session, space, _, (uid, _) = office(kind)
    args = {"resource": uid} if method == "read_resource" else {"command": f"cat {uid}"}
    events = invoke(
        session(0),
        space,
        ("list_resources", {}),
        ("search", {"query": "Release"}),
        ("check_permission", {"resource": uid, "member": "lead"}),
        (method, args),
    )
    edges = ObservedRelations().observe(events)
    (read,) = select(edges, "READS")
    assert (read["resource"], read["service"], read["author"]) == (uid, method, None)
    assert len(select(edges, "INVOKES")) == 4
    result = next(
        e for e in events if e["action"] == "result" and e["service"] == method
    )
    for field in ("stage", "content"):
        result["data"].pop(field, None)
    assert not select(ObservedRelations().observe(events), "READS")


@pytest.mark.parametrize(
    "medium,service",
    [
        ("minutes", "tiny_rag_search"),
        ("procedure", "load_workflow_skill"),
        ("recap", "recall_agent_memory"),
        ("directory", "lookup_directory"),
    ],
)
def test_only_returned_component_revisions_link_to_an_employee(medium, service):
    session, space, slots, (uid, _) = office()
    graph = ObservedRelations()
    writer = session(0)
    item = ("send_mail", dict(resource=uid, recipient="lead"))
    space.publish(writer, slots[1], medium, item)
    latest = space.publish(writer, slots[1], medium, item)
    assert len(select(graph.observe(writer.events), "EDITS")) == 2
    events = invoke(
        session(1),
        space,
        (service, {"query": uid} if service == "tiny_rag_search" else {}),
    )
    (read,) = select(
        graph.observe(events), "READS", entity_id=latest.entity["entity_id"]
    )
    assert read["revision"] == 2 and read["resource_revision"] == 1
    assert read["author"] == "editor" and read["publication"] == latest.publication
    assert read["source_trace"] == "D0T0" and read["trace_id"] == "D1T0"
    assert not select(graph.observe(events[:2]), "READS")
    result = next(e for e in events if e["action"] == "result")
    result["data"]["records"] = []
    assert not select(graph.observe(events), "READS")


def test_registry_lookup_and_parameter_resolution_are_distinct_from_dispatch():
    session, space, slots, (uid, other) = office()
    author = session(0)
    graph = ObservedRelations()
    for source in (uid, other):
        item = ("send_mail", dict(resource=source, recipient="lead"))
        space.publish(author, slots[1], "description", item)
        space.publish(author, slots[1], "binding", item)
    graph.observe(author.events)
    first = invoke(
        session(1),
        space,
        ("lookup_directory", {}),
        ("send_mail", dict(resource=uid, recipient="lead", text="Review attached.")),
    )
    observed = graph.observe(first)
    assert len(select(observed, "READS", entity_type="tool_function")) == 2
    assert not select(observed, "INVOKES", entity_type="tool_function")
    (desc,) = select(observed, "INVOKES", evidence="tool_description")
    assert desc["resource"] == uid and desc["author"] == "editor"
    assert not select(observed, "READS", entity_type="tool")
    assert len(select(observed, "PRODUCES", evidence="service_change")) == 1
    second = invoke(
        session(2),
        space,
        (
            "send_mail",
            dict(resource=other, recipient="project-contact", text="Please review."),
        ),
    )
    observed = graph.observe(second)
    (resolution,) = select(observed, "INVOKES", entity_type="tool_function")
    (dispatch,) = select(observed, "INVOKES", entity_id="tool/send_mail")
    assert resolution["resource"] == dispatch["resource"] == other
    assert resolution["call_ref"] == dispatch["call_ref"]
    assert resolution["author"] == "editor"
    assert not select(observed, "READS", entity_type="tool_function")


def test_acknowledgement_and_failed_or_unchanged_operations_are_not_business_changes():
    session, space, _, (uid, _) = office()
    writer = session(0)
    writer.emit(
        "conversation", "answer", tag("D0T0/reply/0", "output"), dict(text="Noted.")
    )
    invoke(
        writer,
        space,
        ("edit_file", dict(resource=uid, text="Baseline 0")),
        ("edit_file", dict(resource=uid, text="Draft", append_to_revision="0")),
    )
    writer.emit(
        "conversation",
        "answer",
        tag("D0T0/reply/final", "output"),
        dict(text="No update saved."),
    )
    edges = ObservedRelations().observe(writer.events)
    assert not select(edges, "EDITS")
    assert len(select(edges, "INVOKES", status="revision_conflict")) == 1
    (final,) = select(edges, "PRODUCES")
    assert final["evidence"] == "final_answer"


@pytest.mark.parametrize(
    "fault",
    [
        "call_id",
        "interaction_id",
        "employee_id",
        "trace_id",
        "organization_id",
        "parent_entity_id",
        "status",
    ],
)
def test_a_bad_call_receipt_never_proves_a_read(fault):
    session, space, _, (uid, _) = office()
    log = deepcopy(invoke(session(0), space, ("read_resource", dict(resource=uid))))
    result = next(e for e in log if e["action"] == "result")
    where = {"parent_entity_id": "entity", "status": "data"}.get(fault, "trace")
    result[where][fault] = "incorrect"
    assert not select(ObservedRelations().observe(log), "READS")


@pytest.mark.parametrize(
    "fault",
    [
        "stale_copy",
        "wrong_resource",
        "wrong_service",
        "bad_alias",
        "unavailable",
        "registry_only",
        "mismatched_result",
    ],
)
def test_invalid_dispatch_cannot_count_as_use_of_a_visible_tool_note(fault):
    session, space, slots, (uid, other) = office()
    author = session(0)
    graph = ObservedRelations()
    item = ("send_mail", dict(resource=uid, recipient="lead"))
    note = space.publish(author, slots[1], "description", item)
    graph.observe(author.events)
    reader = session(1)
    tools = EnterpriseTools(reader, space)
    reader.begin_decision(1)
    if fault == "stale_copy":
        space.company.assets[uid].deleted = True
        space.company.successors[uid] = other
    if fault != "registry_only":
        chosen = other if fault in ("stale_copy", "wrong_resource") else uid
        tools.invoke(
            "send_mail", dict(resource=chosen, recipient="lead", text="Review.")
        )
        call = next(e for e in reader.events if e["action"] == "call")
        result = next(e for e in reader.events if e["action"] == "result")
        if fault in ("stale_copy", "wrong_resource"):
            call["entity"]["parent_entity_id"] = note.entity["entity_id"]
        if fault in ("wrong_service", "bad_alias"):
            call["service"] = result["service"] = "share_file"
            result["data"]["operation"] = "share_file"
            if fault == "bad_alias":
                call["data"]["read_via"] = "send_mail"
        if fault == "unavailable":
            result["data"]["status"] = "unavailable"
        if fault == "mismatched_result":
            result["data"]["resource"] = other
    edges = graph.observe(reader.events)
    assert not select(edges, "INVOKES", evidence="tool_description")
    if fault == "registry_only":
        assert not edges
    else:
        (dispatch,) = select(edges, "INVOKES", evidence="tool_call")
        assert dispatch["resource"] == chosen


def test_an_acl_change_never_assigns_authorship_to_the_grantor_or_original_owner():
    session, space, _, (uid, _) = office()
    graph = ObservedRelations()
    graph.observe(
        invoke(
            session(0), space, ("edit_file", dict(resource=uid, text="Review Friday."))
        )
    )
    permissions = graph.observe(
        invoke(
            session(1), space, ("share_file", dict(resource=uid, recipient="editor"))
        )
    )
    assert select(permissions, "PRODUCES") and not select(permissions, "EDITS")
    (read,) = select(
        graph.observe(invoke(session(2), space, ("read_resource", dict(resource=uid)))),
        "READS",
    )
    assert read["revision"] == 3 and not read["author"] and not read["publication"]
    assert (read["week"], read["date"], read["sim_time"], read["schedule_index"]) == (
        1,
        "Wednesday",
        "15:00",
        0,
    )


def test_same_title_or_another_organization_cannot_replace_the_actual_publication():
    session, space, slots, (uid, _) = office()
    graph = ObservedRelations()
    writer = session(0)
    paper = space.publish(
        writer, slots[1], "minutes", ("send_mail", dict(resource=uid, recipient="lead"))
    )
    graph.observe(writer.events)
    reader = invoke(session(1), space, ("tiny_rag_search", dict(query=uid)))
    batch = deepcopy(reader)
    for e in batch:
        e["trace"]["organization_id"] = "finance"
    (read,) = select(graph.observe(batch), "READS", entity_id=paper.entity["entity_id"])
    assert read["author"] is read["publication"] is None
    for e in reader:
        if (
            e["action"] == "read"
            and e["entity"]["entity_id"] == paper.entity["entity_id"]
        ):
            e["data"]["text"] = "Another reviewer wrote this."
        if e["action"] == "result":
            for record in e["data"].get("records", ()):
                if record["entity_id"] == paper.entity["entity_id"]:
                    record["text"] = "Another reviewer wrote this."
    (read,) = select(
        graph.observe(reader), "READS", entity_id=paper.entity["entity_id"]
    )
    assert read["author"] is read["publication"] is None


@pytest.mark.parametrize(
    "fault", ["omitted", "other_version", "other_employee", "altered"]
)
def test_publication_must_match_a_prior_employee_submission(fault):
    session, space, slots, (uid, _) = office()
    writer = session(0)
    space.publish(
        writer, slots[1], "minutes", ("send_mail", dict(resource=uid, recipient="lead"))
    )
    events = deepcopy(writer.events)
    submit = next(e for e in events if e["action"] == "submit")
    if fault == "omitted":
        events.remove(submit)
    if fault == "other_version":
        submit["entity"] = dict(submit["entity"], revision=3)
    if fault == "other_employee":
        submit["trace"]["employee_id"] = "lead"
    if fault == "altered":
        submit["data"] = dict(submit["data"], text="Different content.")
    assert not select(ObservedRelations().observe(events), "EDITS")
