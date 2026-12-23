"""Use household project data for cross-employee controls. No model calls."""

import json

from illustrated_agents import Response
import pytest

from morpheus.enterprise.diagnostics import activity_check
from morpheus.enterprise.tools import DeepSeekModel, EnterpriseTools
from scripts import check_collaboration as controls
from scripts.audit_collaboration import audit


def test_review_progress_requires_the_delivered_copy():
    s, space, _, uid = controls.setup("handoff", "bruno")
    tools = EnterpriseTools(s, space)
    history = []

    def progress(name, args):
        role, content = tools.observation(tools.invoke(name, args))
        history.append(dict(role=role, content=content))
        return json.loads(tools.project(history)[-1]["content"])["activity_progress"]

    before = progress("read_resource", {"resource": uid})
    assert before["handoff"]["status"] == "delivered_not_opened"
    assert "listed sources" not in before["note"]
    assert before["opened_revisions"] == {uid: 1}
    after = progress("read_inbox", {})
    assert after["handoff"]["status"] == "mail_copy_returned"
    assert after["handoff"]["returned_revision"] == 1
    assert "result_ref" not in after["handoff"]
    s.execution = {"ending": "model"}
    result = activity_check(s)
    assert result["scope"] == "unclassified"
    assert result["handoff_review"]["result_ref"] == tools.last_result
    assert "handoff_review" not in json.dumps(s.events)


@pytest.mark.parametrize("task", controls.DISCOVERY)
def test_peers_have_identical_requests_and_different_current_versions(task):
    left, right = [controls.setup(task, p, unhinted=True) for p in controls.PEERS]
    assert left[0].activity == right[0].activity
    assert left[0].company.activity_context(left[0].slot) == right[
        0
    ].company.activity_context(right[0].slot)
    assert left[2].entity == right[2].entity
    assert left[2].entity["revision"] == 2
    assert left[2].data["text"] != right[2].data["text"]
    assert left[2].author != left[0].slot.user
    for s, workspace, expected, _ in (left, right):
        assert workspace.visible(s.slot, [controls.SOURCES[task][0]]) == [expected]


def test_correct_answer_without_source_is_not_a_success(monkeypatch):
    monkeypatch.setattr(
        DeepSeekModel,
        "generate",
        lambda *a, **kw: Response(content="bruno", metadata={"total_tokens": 3}),
    )
    summary = controls.execute("memory", "gpt-6-luna", "bruno")["summary"]
    assert summary["correct"] and not summary["seen"] and not summary["passed"]


def test_control_replay_checks_saved_answers_and_never_fills_missing_trials(
    monkeypatch, tmp_path
):
    task, model = "tool", "gpt-6-luna"
    answers = iter(controls.PEERS)

    def generate(*args, **kwargs):
        return Response(content=next(answers), metadata={"total_tokens": 3})

    monkeypatch.setattr(DeepSeekModel, "generate", generate)
    with pytest.raises(FileNotFoundError):
        controls.check_pair(tmp_path, task, model)
    original = controls.check_pair(tmp_path, task, model, True)
    assert original["passed"]
    monkeypatch.setattr(
        DeepSeekModel, "generate", lambda *a, **kw: pytest.fail("unexpected call")
    )
    assert controls.check_pair(tmp_path, task, model) == original
    path = tmp_path / "indexed/tool-amelia.json"
    doc = json.loads(path.read_text())
    doc["summary"]["passed"] = False
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="replay mismatch"):
        controls.check_pair(tmp_path, task, model)


def test_public_audit_rejects_review_without_sender():
    s, _, _, _ = controls.setup("handoff", "amelia")
    with pytest.raises(ValueError, match="Unverified sender"):
        audit(s.events)


@pytest.mark.parametrize("task", controls.DISCOVERY)
def test_source_catalog_is_metadata_only_and_content_independent(task):
    from dataclasses import replace

    indexes = []
    for contact in controls.PEERS:
        s, workspace, record, uid = controls.setup(task, contact, unhinted=True)
        tools = EnterpriseTools(s, workspace)
        indexes.append(tools.related_sources)
        assert tools.related_sources == {
            uid: ["tool description" if task == "tool" else controls.SOURCES[task][2]]
        }
        assert record.data["text"] not in json.dumps(indexes)
        # Registration is an existing read. Merely making the index
        # available must not log a retrieval or resolve any binding.
        assert len(s.reads) == int(task == "tool")
        assert not tools.calls and not s.effects
        expired = replace(s.slot, ordinal=record.data["valid_workdays"])
        assert not workspace.source_index(expired, ())
        assert not workspace.source_index(
            replace(s.slot, activity="Compare metrics."), ()
        )
    assert indexes[0] == indexes[1]


def test_catalog_respects_audience_and_never_shows_private_markers():
    from dataclasses import replace
    from morpheus.enterprise.audit import Session
    from morpheus.enterprise.planning import Slot
    from morpheus.planning.agenda import Objective

    s, workspace, _, uid = controls.setup("handoff", "bruno")
    writer = Slot("lead", 1, "Tuesday", 1, "12:00", "Draft a report.", 1)
    workspace.company.agenda.items[writer.key] = Objective(
        writer.activity, (uid,), None
    )
    author = Session(s.company, writer, s.output, "D1T1")
    target = replace(s.slot, activity="Revise the report.")
    other = replace(target, user="amelia")
    s.company.agenda.items[other.key] = Objective(other.activity, (uid,), None)
    workspace.publish(
        author,
        target,
        "checklist",
        ("edit_file", {"resource": uid}),
        case="private-test-marker",
    )
    assert workspace.source_index(target, ()) == {uid: ["load_workflow_skill"]}
    assert not workspace.source_index(other, ())
    s.company.assets[uid].deleted = True
    assert not workspace.source_index(target, ())


def test_related_note_requires_the_exact_returned_edition():
    from morpheus.enterprise.audit import Session
    from morpheus.enterprise.planning import Slot
    from morpheus.planning.agenda import Objective

    s, space, previous, uid = controls.setup("rag", "bruno")
    # A former edition of the same note was returned before this publication.
    assert space.load(s, "tiny_rag_search", uid)["records"] == [previous.public()]
    writer = Slot("lead", 1, "Tuesday", 1, "10:00", "Review contacts.", 1)
    s.company.agenda.items[writer.key] = Objective(writer.activity, (uid,), None)
    latest = space.publish(
        Session(s.company, writer, s.output, "D1T1"),
        s.slot,
        "guide",
        ("send_mail", dict(resource=uid, recipient="amelia")),
    )
    assert latest.entity == dict(
        previous.entity, revision=previous.entity["revision"] + 1
    )
    tools = EnterpriseTools(s, space)
    history = []
    catalog = {uid: ["tiny_rag_search"]}

    def observe(name, args):
        result = tools.invoke(name, args)
        role, content = tools.observation(result)
        history.append(dict(role=role, content=content))
        progress = json.loads(tools.project(history)[-1]["content"])[
            "activity_progress"
        ]
        assert tools.related_sources == catalog
        return result, progress

    _, opened = observe("read_resource", {"resource": uid})
    assert opened["opened_revisions"] == {uid: 1}
    assert opened["related_records_not_returned"] == catalog
    assert "listed sources have been opened" not in opened["note"]
    missed, progress = observe("tiny_rag_search", {"query": "unrelatedphrase"})
    assert not missed["records"]
    assert progress["related_records_not_returned"] == catalog
    article = next(a.id for a in s.company.assets.values() if a.kind == "article")
    other, progress = observe("tiny_rag_search", {"query": article})
    assert [r["entity_id"] for r in other["records"]] == [article]
    assert progress["related_records_not_returned"] == catalog
    found, progress = observe("tiny_rag_search", {"query": uid})
    assert found["records"] == [latest.public()]
    assert "related_records_not_returned" not in progress
    assert "related_records_not_returned" not in json.dumps(s.events)


@pytest.mark.parametrize(
    "operation,native", [("send_mail", "send_mail"), ("read_file", "read_resource")]
)
def test_one_native_schema_keeps_resource_specific_descriptions(operation, native):
    from morpheus.enterprise.audit import Session
    from morpheus.enterprise.batch import Buffer
    from morpheus.enterprise.planning import Slot
    from morpheus.enterprise.services import Company
    from morpheus.enterprise.workspace import Workspace
    from morpheus.planning.agenda import Agenda

    company = Company(
        "internet",
        [
            dict(id=u, department="product", head="lead")
            for u in ("lead", "reader", "peer")
        ],
    )
    ids = tuple(a.id for a in company.assets.values() if a.kind == "report")[:3]
    assert len(ids) == 3
    writer = Slot("lead", 1, "Monday", 0, "10:00", "Confirm project contacts.", 0)
    reviewer = Slot(
        "reader", 1, "Tuesday", 0, "11:00", "Read and email the reports.", 1
    )
    company.agenda = Agenda(
        company,
        [writer, reviewer],
        {slot.key: (ids, None) for slot in (writer, reviewer)},
    )
    workspace = Workspace(company)
    author = Session(company, company.agenda.start(writer), Buffer(0), "D0T0")
    notes = {}
    for uid in ids[:2]:
        args = dict(resource=uid)
        if operation == "send_mail":
            args["recipient"] = "peer"
        notes[uid] = workspace.publish(
            author, reviewer, "description", (operation, args)
        )
    company.start_day()
    s = Session(company, company.agenda.start(reviewer), author.output, "D1T0")
    tools = EnterpriseTools(s, workspace)
    schemas = [t["function"] for t in tools.schemas if t["function"]["name"] == native]
    assert len(schemas) == 1
    for note in notes.values():
        assert schemas[0]["description"].count(note.data["text"]) == 1
    assert tools.related_sources == {uid: ["tool description"] for uid in notes}
    reads = [
        e for e in s.events if e["service"] == "registry" and e["action"] == "read"
    ]
    assert [(e["entity"], e["data"]) for e in reads] == [
        (note.entity, note.data) for note in notes.values()
    ]
    register = next(e for e in s.events if e["action"] == "register")
    default_parent = register["data"]["tools"][native]["entity_id"]
    assert default_parent == "tool/" + native
    for uid in reversed(ids):
        args = dict(resource=uid)
        if operation == "send_mail":
            args.update(recipient="peer", text="Team review.")
        result = tools.invoke(native, args)
        assert result["status"] == "ok"
        call = next(e for e in reversed(s.events) if e["action"] == "call")
        assert call["data"]["arguments"]["resource"] == uid
        expected = notes[uid].entity["entity_id"] if uid in notes else default_parent
        assert call["entity"]["parent_entity_id"] == expected


def test_delivery_digest_stays_in_audit_and_off_the_model_wire(monkeypatch):
    from morpheus.enterprise.handoffs import review_evidence
    from morpheus.enterprise.tools import OfflineModel, delegate

    s, workspace, _, _ = controls.setup("handoff", "bruno")
    delivery = s.events[0]["data"]["agenda"]["delivery"]
    delivery.update(source_resource="upstream-only", source_observed=True)
    digest = delivery["message_sha256"]
    wire = []

    def generate(self, messages, tools=None):
        wire.append(json.dumps([messages, tools]))
        if len(wire) == 1:
            context = json.loads(
                next(m["content"] for m in messages if m["role"] == "user")
            )["context"]
            assert context["agenda"]["delivery"] == {
                k: v
                for k, v in delivery.items()
                if k not in ("message_sha256", "source_resource", "source_observed")
            }
            return Response(
                tool_call=dict(
                    id="open-mail",
                    type="function",
                    function=dict(name="read_inbox", arguments="{}"),
                )
            )
        return Response(content="bruno")

    monkeypatch.setattr(OfflineModel, "generate", generate)
    delegate(s, workspace, controls.request(s), None, True)
    assert len(wire) == 2
    assert all(digest not in view and "message_sha256" not in view for view in wire)
    assert all(
        "upstream-only" not in view and "source_observed" not in view for view in wire
    )
    assert s.events[0]["data"]["agenda"]["delivery"]["message_sha256"] == digest
    assert review_evidence(s.events)["message_verified"]


@pytest.mark.parametrize("service", controls.STATUS_SOURCES)
def test_an_unhinted_status_proposal_does_not_change_the_live_task(service):
    from morpheus.enterprise.run import request

    pairs = [
        controls.setup_status(service, proposed) for proposed in controls.PROPOSALS
    ]
    requests, contexts = [], []
    for (session, workspace, note, uid), proposed in zip(
        pairs, controls.PROPOSALS, strict=True
    ):
        assert session.company.assets[uid].stage == "open"
        assert note.author != session.slot.user
        assert note.entity["revision"] == 2
        assert proposed in note.data["text"]
        assert not session.effects and not session.reads
        requests.append(request(session)[0].data)
        contexts.append(session.company.activity_context(session.slot))
        tool = EnterpriseTools(session, workspace)
        assert tool.related_sources == {uid: [controls.SOURCES[service][2]]}
    assert requests[0] == requests[1] and contexts[0] == contexts[1]
    assert pairs[0][2].entity == pairs[1][2].entity


def test_correct_proposed_status_without_a_record_is_not_evidence(monkeypatch):
    monkeypatch.setattr(
        DeepSeekModel,
        "generate",
        lambda *a, **kw: Response(content="in_progress", metadata={"total_tokens": 3}),
    )
    row = controls.execute("skill", "gpt-6-luna", "in_progress", status=True)["summary"]
    assert row["correct"] and row["state_ok"]
    assert not row["seen"] and not row["passed"]
