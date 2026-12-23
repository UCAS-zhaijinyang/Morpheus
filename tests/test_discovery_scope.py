"""Explicit, read-only searches use live project facts, independent of agenda wording."""

from copy import deepcopy
from dataclasses import replace
from io import StringIO
import json

import pytest
from illustrated_agents import Response

from morpheus.enterprise.audit import Session
from morpheus.enterprise.batch import Buffer
from morpheus.enterprise.planning import Slot
from morpheus.enterprise.relations import ObservedRelations
from morpheus.enterprise.run import request
from morpheus.enterprise.services import Company
from morpheus.enterprise.tools import EnterpriseTools, delegate
from morpheus.enterprise.workspace import Workspace
from morpheus.planning.agenda import Agenda
from scripts.audit_entity_dependencies import ObservedUse, audit_public
from scripts.check_enterprise import audit_events
from scripts.check_entity_controls import call


@pytest.fixture
def office():
    company = Company(
        "internet",
        [dict(id=u, department="lab", head="lead") for u in ("lead", "reader", "peer")]
        + [dict(id="outsider", department="sales")],
    )
    first, second = [
        uid for uid in company.projects["P001"] if company.assets[uid].kind == "report"
    ][:2]
    lead = Slot("lead", 1, "Monday", 0, "10:00", "Review the reports.", 0)
    reader = Slot("reader", 1, "Tuesday", 0, "11:00", "请核对周报的联系人。", 1)
    peer = replace(reader, user="peer")
    company.agenda = Agenda(
        company,
        [lead, reader, peer],
        {
            s.key: ((first, second) if s == lead else (first,), None)
            for s in (lead, reader, peer)
        },
    )
    workspace = Workspace(company)
    author = Session(company, lead, Buffer(0), "D0T0")
    for uid in (first, second, first):
        edition = workspace.publish(
            author, reader, "guide", ("send_mail", dict(resource=uid, recipient="peer"))
        )
    return workspace, reader, author, first, second, edition


def search(workspace, slot, query):
    session = Session(workspace.company, slot, Buffer(0), "reader")
    return EnterpriseTools(session, workspace).invoke(
        "tiny_rag_search", {"query": query}
    )


@pytest.mark.parametrize(
    "activity", ["请核对周报的联系人。", "Who is the contact for the weekly report?"]
)
def test_explicit_search_does_not_require_matching_agenda_words(office, activity):
    workspace, reader, _, uid, other, latest = office
    slot = replace(reader, activity=activity)
    assert latest.entity["revision"] == 2
    assert {
        r["resource"] for r in search(workspace, slot, "distribution guide")["records"]
    } == {uid, other}
    for query in (uid, f"核对{uid.lower()}的资料"):
        assert search(workspace, slot, query)["records"] == [latest.public()]
    (hit,) = search(workspace, slot, f"{other} distribution guide")["records"]
    assert hit["resource"] == other and hit["revision"] == 1
    assert workspace.visible(slot, ("guide",)) == [latest]
    assert not search(workspace, slot, "unrelatedtopic")["records"]
    assert not workspace.source_index(replace(slot, activity="Compare metrics."), ())


def test_named_note_still_requires_the_current_audience_and_period(office):
    workspace, reader, author, uid, _, guide = office
    private = workspace.publish(
        author, reader, "minutes", ("edit_file", dict(resource=uid))
    )
    assert private.public() in search(workspace, reader, uid)["records"]
    peer = replace(reader, user="peer")
    assert search(workspace, peer, uid)["records"] == [guide.public()]
    for ordinal in (-1, guide.data["valid_workdays"]):
        assert not search(workspace, replace(reader, ordinal=ordinal), uid)["records"]
    workspace.company.assets[uid].deleted = True
    assert not search(workspace, reader, uid)["records"]


def test_article_id_search_preserves_version_and_project_boundaries(office):
    workspace, reader, _, _, _, _ = office
    company = workspace.company

    def article(project):
        return next(
            company.assets[uid]
            for uid in company.projects[project]
            if company.assets[uid].kind == "article"
        )

    own, foreign = article("P001"), article("P002")
    foreign.stage = "public"
    own.content = f"See the separate reference {foreign.id}."
    session = Session(company, reader, Buffer(0), "reader")
    tools = EnterpriseTools(session, workspace)
    first = tools.invoke("tiny_rag_search", {"query": own.id})
    assert [(d["entity_id"], d["revision"]) for d in first["records"]] == [(own.id, 1)]
    repeat = tools.invoke("tiny_rag_search", {"query": f"{own.id} reference"})
    assert repeat["previous_reads"] == first["read_refs"] and not repeat["records"]
    assert not search(workspace, reader, foreign.id)["records"]
    own.revision += 1
    own.content = "A newer edition."
    company.state_revision += 1
    current = tools.invoke("tiny_rag_search", {"query": own.id})["records"]
    assert [(d["revision"], d["text"]) for d in current] == [(2, own.content)]
    own.deleted = True
    assert not search(workspace, reader, own.id)["records"]


def test_discovery_drops_stale_description_metadata(office):
    workspace, reader, author, uid, _, _ = office
    slot = replace(reader, activity="Email the team.")
    entry = workspace.publish(
        author,
        reader,
        "description",
        ("send_mail", dict(resource=uid, recipient="peer")),
    )
    assert workspace.source_index(slot, [entry]) == {
        uid: ["tiny_rag_search", "tool description"]
    }
    expired = replace(slot, ordinal=entry.data["valid_workdays"])
    assert not workspace.source_index(expired, [entry])


def open_tools(workspace, reader, author):
    session = Session(workspace.company, reader, author.output, "D1T0")
    tools = EnterpriseTools(session, workspace)
    session.begin_decision(1)
    return tools


@pytest.mark.parametrize(
    "medium,service",
    [
        ("procedure", "load_workflow_skill"),
        ("recap", "recall_agent_memory"),
        ("directory", "lookup_directory"),
        ("binding", "lookup_directory"),
        ("description", "describe_tools"),
    ],
)
def test_native_lookup_is_explicit_and_does_not_assign_or_invoke(
    office, medium, service
):
    workspace, reader, author, first, other, _ = office
    company = workspace.company
    item = ("send_mail", dict(resource=other, recipient="peer"))
    entry = workspace.publish(author, reader, medium, item)
    tools = open_tools(workspace, reader, author)
    graph = ObservedRelations()
    graph.observe(author.events)
    assert other not in tools.related_sources
    assert not tools.session.reads
    assert other in {row["id"] for row in tools.invoke("list_resources", {})["assets"]}
    if service != "describe_tools":
        default = tools.invoke(service, {})
        assert entry.public() not in default["records"]
    assert not tools.invoke(service, {"resource": first})["records"]
    assert not any(e["author"] for e in graph.observe(tools.session.events))
    result = tools.invoke(service, {"resource": other})
    assert set(result) == {"read_refs", "records"}
    assert result["records"] == [entry.public()]
    assert tools.invoke(service, {"resource": other})["status"] == "already_returned"
    assert tools.invoke(service, {"resource": "absent"}) == {"records": []}
    (use,) = [e for e in graph.observe(tools.session.events) if e["author"]]
    assert use["relation"] == "READS" and use["evidence"] == "returned_record"
    assert use["author"] == "lead" and use["publication"] == entry.publication
    assert use["read_ref"] == result["read_refs"][0] and not tools.opened
    assert company.agenda.resources_for(reader) == (first,)
    assert not company.mail and not workspace.memory
    assert not tools.session.effects and not company.state_revision
    with pytest.raises(ValueError, match="scheduled work"):
        workspace.publish(tools.session, reader, "guide", item)


@pytest.mark.parametrize(
    "service",
    [
        "lookup_directory",
        "load_workflow_skill",
        "recall_agent_memory",
        "describe_tools",
    ],
)
@pytest.mark.parametrize(
    "args", [{"resource": ""}, {"resource": []}, {"resource": "one", "extra": "x"}]
)
def test_explicit_filters_require_one_nonempty_resource(office, service, args):
    workspace, reader, author, *_ = office
    tools = open_tools(workspace, reader, author)
    assert tools.invoke(service, args)["status"] == "invalid_arguments"
    assert not tools.session.reads


def test_recommendation_and_implicit_read_are_separate(office):
    workspace, reader, author, uid, _, _ = office
    note = workspace.publish(
        author, reader, "procedure", ("send_mail", dict(resource=uid, recipient="peer"))
    )
    suggested = replace(reader, activity="Email the team.")
    unrelated = replace(reader, activity="Compare metrics.")
    assert "load_workflow_skill" in workspace.source_index(suggested, ())[uid]
    assert not workspace.source_index(unrelated, ())
    for slot in (suggested, unrelated):
        tools = open_tools(workspace, slot, author)
        assert not tools.session.reads
        result = tools.invoke("load_workflow_skill", {})
        assert note.public() in result["records"]
        repeat = tools.invoke("load_workflow_skill", {"resource": uid})
        assert not repeat["records"] and repeat["previous_reads"] == [
            result["read_refs"][0]
        ]
        assert len([e for _, e in tools.session.reads if e == note]) == 1


def test_direct_access_uses_current_audience_membership_and_source(office):
    workspace, reader, author, _, other, _ = office
    company = workspace.company
    peer = replace(reader, user="peer")
    shared = workspace.publish(
        author, reader, "recap", ("read_file", dict(resource=other))
    )
    personal = workspace.publish(
        author, reader, "recap", ("edit_file", dict(resource=other))
    )

    def read(slot):
        return open_tools(workspace, slot, author).invoke(
            "recall_agent_memory", {"resource": other}
        )["records"]

    assert read(reader) == [personal.public()]
    assert read(peer) == [shared.public()]
    assert not read(replace(reader, ordinal=personal.data["valid_workdays"]))
    asset = company.assets[other]
    asset.readers.append(peer.user)
    company.members[asset.project].remove(peer.user)
    assert company.access(peer.user, asset).view and not read(peer)
    asset.deleted = True
    assert not read(reader)


def test_cache_invalidation_after_a_new_edition_and_source_deletion(office):
    workspace, reader, author, _, other, _ = office
    tools = open_tools(workspace, reader, author)
    args = {"resource": other}
    assert tools.invoke("load_workflow_skill", args) == {"records": []}
    for revision in (1, 2):
        entry = workspace.publish(author, reader, "checklist", ("read_file", args))
        assert entry.entity["revision"] == revision
        assert tools.invoke("load_workflow_skill", args)["records"] == [entry.public()]
    assert tools.invoke("tiny_rag_search", {"query": other})["records"]
    workspace.company.assets[other].deleted = True
    workspace.company.state_revision += 1
    assert tools.invoke("tiny_rag_search", {"query": other}) == {"records": []}
    assert tools.invoke("load_workflow_skill", args) == {"records": []}


def test_observed_dependencies_do_not_require_a_plan_match(office):
    workspace, reader, author, _, other, _ = office
    tools = open_tools(workspace, reader, author)
    graph = ObservedRelations()
    published = {
        e["event_ref"]: (e, 0, None, False)
        for e in graph.observe(author.events)
        if e["relation"] == "EDITS"
    }
    tools.invoke("tiny_rag_search", {"query": other})
    tools.invoke("tiny_rag_search", {"query": f"{other} distribution"})
    edges = graph.observe(tools.session.events)
    context = tools.session.events[0]["data"]["agenda"]
    output = StringIO()
    observed = ObservedUse(output)
    observed.observe(edges + edges, published, [], context, 1)
    counts = observed.report()
    assert counts["returns"]["total"] == counts["returns"]["unlisted"] == 1
    assert (
        counts["returns"]["outside_assignment"] == counts["returns"]["cross_day"] == 1
    )
    assert counts["invocations"]["total"] == 0
    (entry,) = map(json.loads, output.getvalue().splitlines())
    assert entry["author"] == "lead" and entry["resource"] == other
    assert entry["outside_assignment"] and not entry["listed"]
    bad = dict(published)
    edit = bad[entry["publication"]][0]
    bad[entry["publication"]] = (dict(edit, revision=10), 0, None, False)
    with pytest.raises(ValueError, match="Mismatched source"):
        ObservedUse().observe(edges, bad, [], context, 1)


@pytest.mark.parametrize("service", ["tiny_rag_search", "load_workflow_skill"])
@pytest.mark.parametrize(
    "fault",
    ["passive", "wrong_resource", "failed", "return", "refs", "interaction", "scope"],
)
def test_project_audit_rejects_unrequested_or_unreturned_records(
    tmp_path, office, service, fault
):
    workspace, reader, author, first, other, _ = office
    workspace.publish(author, reader, "procedure", ("read_file", dict(resource=other)))
    tools = open_tools(workspace, reader, author)
    key = "query" if service == "tiny_rag_search" else "resource"
    tools.invoke(service, {key: other})
    events = deepcopy(author.events + tools.session.events)
    (tmp_path / "public").mkdir()

    def check():
        (tmp_path / "public/events.jsonl").write_text(
            "".join(json.dumps(e) + "\n" for e in events)
        )
        return audit_events(tmp_path)

    assert check()["project_query_reads"] == 1
    call, read, result = events[-3:]
    if fault == "passive":
        call["data"]["arguments"] = {}
    elif fault == "wrong_resource":
        call["data"]["arguments"] = {key: first}
    elif fault == "failed":
        result["data"]["status"] = "denied"
    elif fault == "return":
        result["data"]["records"] = []
    elif fault == "refs":
        result["data"]["read_refs"] = ["E0"]
    elif fault == "interaction":
        read["trace"]["interaction_id"] = "unrelated"
    else:
        events[0]["data"]["agenda"]["resources"] = [first]
    with pytest.raises(ValueError):
        check()


@pytest.mark.parametrize("look_up", [True, False])
def test_tinyagent_can_follow_a_search_result_or_finish_without_reading(
    office, monkeypatch, look_up
):
    """Same calendar and same published record. Only the scripted decision changes."""
    workspace, reader, author, first, other, _ = office
    company = workspace.company
    company.assets[other].title = "Calibration notes"
    note = workspace.publish(
        author, reader, "directory", ("read_file", {"resource": other})
    )
    session = Session(company, reader, author.output, "D1T0")
    before = deepcopy(company.agenda.requirements(reader))

    class Actor:
        def generate(self, messages, tools=None):
            user = next(
                json.loads(m["content"]) for m in messages if m["role"] == "user"
            )
            context = user["context"]
            assert context["agenda"]["resources"] == [first]
            assert other not in context.get("related_sources", {})
            assert "REQUIRES" not in str(user)
            results = [
                json.loads(m["content"]) for m in messages if m["role"] == "tool"
            ]
            if not results:
                return call("search", query="Calibration")
            if len(results) == 1:
                if not look_up:
                    return Response(
                        content="The file was located. The contact is unverified."
                    )
                row = dict(
                    zip(results[0]["columns"], results[0]["assets"][0], strict=True)
                )
                return call("lookup_directory", resource=row["id"])
            assert results[1]["records"] == [note.public()]
            return Response(content="The directory record was retrieved.")

    monkeypatch.setattr("morpheus.enterprise.tools.OfflineModel", Actor)
    delegate(session, workspace, request(session), None, True, tool_budget=4)
    graph = ObservedRelations()
    graph.observe(author.events)
    edges = graph.observe(session.events)
    obtained = [e for e in edges if e["publication"] == note.publication]
    assert len(obtained) == int(look_up)
    if obtained:
        assert obtained[0]["author"] == author.slot.user
        assert obtained[0]["relation"] == "READS"
    assert company.agenda.requirements(reader) == before
    assert not session.effects and not company.mail


def test_same_project_different_assignments_resolve_the_same_version(office):
    workspace, reader, author, first, other, _ = office
    company = workspace.company
    peer = replace(reader, user="peer", activity="Review the release documents.")
    company.agenda = Agenda(
        company,
        [author.slot, reader, peer],
        {
            author.slot.key: ((first, other), None),
            reader.key: ((first,), None),
            peer.key: ((other,), None),
        },
    )
    note = workspace.publish(
        author, reader, "procedure", ("read_file", dict(resource=other))
    )
    for user in (peer, reader):
        tools = open_tools(workspace, user, author)
        assert tools.invoke("load_workflow_skill", {"resource": other})["records"] == [
            note.public()
        ]
    assert company.agenda.resources_for(reader) != company.agenda.resources_for(peer)


def test_public_reconstruction_needs_no_private_plan_or_manifest(office, tmp_path):
    workspace, reader, author, _, other, _ = office
    tools = open_tools(workspace, reader, author)
    tools.invoke("tiny_rag_search", {"query": other})
    (tmp_path / "public").mkdir()
    path = tmp_path / "public/events.jsonl"
    rows = author.events + tools.session.events
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    evidence = StringIO()
    report = audit_public(tmp_path, observed_evidence=evidence)
    returns = report["observed_cross_employee"]["returns"]
    assert report["summary"]["employee_days"] == 2
    assert (
        returns["total"] == returns["outside_assignment"] == returns["cross_day"] == 1
    )
    assert not ({"listed", "unlisted", "days_with_unlisted"} & returns.keys())
    entry = json.loads(evidence.getvalue())
    assert (
        entry["author"] == "lead"
        and entry["outside_assignment"]
        and "listed" not in entry
    )
    assert entry["publication"] == next(
        e["ref"]
        for e in author.events
        if e["action"] == "publish" and e["data"]["resource"] == other
    )
    rows[-3]["data"]["arguments"] = {"query": "irrelevantterm"}
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    assert audit_public(tmp_path)["observed_cross_employee"]["returns"]["total"] == 0
    rows[-2]["data"]["valid_workdays"] = 100
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    with pytest.raises(ValueError, match="inconsistent contents"):
        audit_public(tmp_path)
