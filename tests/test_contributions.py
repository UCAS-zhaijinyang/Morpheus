"""A matrix assignment is evidence of membership, never of a completed edit."""

from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from morpheus.enterprise.audit import Output, Session
from morpheus.enterprise.batch import Buffer
from morpheus.enterprise.contributions import DocumentHistory
from morpheus.enterprise.planning import Slot
from morpheus.enterprise.services import Company
from morpheus.enterprise.tools import EnterpriseTools
from morpheus.enterprise.workspace import Workspace


@pytest.fixture
def matrix():
    c = Company(
        "finance",
        [
            dict(id="a", department="north", head="a"),
            dict(id="b", department="south", head="b"),
            dict(id="c", department="south", head="b"),
            dict(id="d", department="north", head="a"),
        ],
    )
    c.members["X001"] = ["c", "b", "a"]
    c.portfolio = dict(
        projects={"X001": dict(title="Review", goal="Check numbers")},
        employees={
            u: dict(
                work_habit="short updates",
                delegation_preference="draft",
                review_preference=f"peer check for {u}",
                application={"dummy": "private field"},
                assignments={
                    "X001": dict(
                        role="reviewer",
                        responsibility="Check totals",
                        collaborators=[v for v in c.members["X001"] if v != u],
                        extra="internal only",
                    )
                },
            )
            for u in c.members["X001"]
        },
    )
    c.add_project_resource(
        "X001",
        dict(
            title="Accounts",
            kind="report",
            classification="internal",
            content="Baseline",
        ),
    )
    return c, c.assets[c.projects["X001"][0]]


def test_department_manager_has_no_unrelated_project_privileges(matrix):
    c, asset = matrix
    assert c.projects_for("a") == ["P001", "X001"]
    assert c.projects_for("d") == ["P001"]
    assert c.people["a"]["lead"] and not c.access("a", asset).manager
    assert not c.people["c"]["lead"] and c.access("c", asset).manager
    assert not c.access("d", asset).view
    assert c.can_publish("a", "c", "checklist", project="X001")
    assert not c.can_publish("a", "c", "checklist")
    assert not c.can_publish("a", "d", "checklist", project="X001")
    assert not c.can_publish("a", "c", "preference", project="X001")
    asset.protected = True
    assert not c.check_permission("c", asset.id, "a")["may_edit_file"]
    with pytest.raises(ValueError, match="not a project member"):
        c.context("d", "X001")
    assert c.team("a") == ["a", "d"]
    c.add_department_resources(
        {
            "south": [
                dict(
                    kind="report",
                    title="Confidential",
                    content="South only",
                    classification="restricted",
                    protected=True,
                )
            ]
        }
    )
    assert c.projects["X001"] == [asset.id]


def test_only_personal_assignment_for_active_project(matrix):
    c, asset = matrix
    c.agenda = SimpleNamespace(
        project_for=lambda s: asset.project,
        context=lambda s: {"resources": [asset.id]},
    )
    slot = Slot("a", 1, "Monday", 0, "10:00", "Review totals.", 0)
    ctx = c.activity_context(slot)
    assert ctx["project"] == "X001" and not ctx["lead"] and ctx["project_lead"] == "c"
    assert ctx["project_assignment"] == dict(
        title="Review",
        goal="Check numbers",
        role="reviewer",
        responsibility="Check totals",
        collaborators=["c", "b"],
        work_habit="short updates",
        delegation_preference="draft",
        review_preference="peer check for a",
    )
    assert c.context("a")["lead"]
    assert c.people["a"]["project"] == "P001"
    asset.readers.append("d")
    ctx = c.activity_context(Slot("d", 1, "Monday", 0, "10:00", "Read only.", 0))
    assert ctx["project"] == "P001" and "project_assignment" not in ctx


def edit_session(company, resource, user, output, operation="edit_file", **kwargs):
    slot = Slot(user, 1, "Monday", 0, "10:00", "Review totals.", 0)
    session = Session(company, slot, output, f"D0T{output.counter}")
    tools = EnterpriseTools(session, Workspace(company))
    tools.invoke(operation, {"resource": resource, **kwargs})
    return session.events


def test_document_history_tracks_live_contributors_across_rewrites(matrix):
    c, asset = matrix
    out, history = Buffer(0), DocumentHistory()
    log = []

    def save(user, operation="edit_file", **kwargs):
        events = edit_session(c, asset.id, user, out, operation, **kwargs)
        log.append(json.loads(json.dumps(events)))
        return list(history.observe(events))

    (first,) = save("a", text="North\nNo change", append_to_revision="1")
    assert first["parent_revision"] == 1 and first["active_authors"] == ["a"]
    assert first["retained"] == [[0, 0, 1]]
    assert first["call_ref"] != first["result_ref"] and first["mode"] == "append"
    assert not save("d", text="Missing grant")
    assert not save("b", text="Stale note", append_to_revision="1")
    assert not save("c", text=asset.content)
    assert not save("c", "share_file", recipient="d")
    (second,) = save("b", text="South", append_to_revision="3")
    assert second["parent_revision"] == 3 and second["previous_content_revision"] == 2
    assert second["active_authors"] == ["a", "b"]
    (third,) = save("c", text="Baseline\nNorth\nNew question")
    assert third["mode"] == "replace" and third["retained"] == [[0, 0, 2]]
    assert third["active_authors"] == ["a", "c"]
    assert third["active_result_refs"] == [first["result_ref"], third["result_ref"]]
    (fourth,) = save("b", text="New basis")
    assert fourth["active_authors"] == ["b"]
    (deleted,) = save("a", "delete_file")
    assert deleted["mode"] == "delete" and not deleted["active_authors"]
    c.start_day()
    new = c.successors[asset.id]
    (recreated,) = history.observe(edit_session(c, new, "c", out, text="Fresh draft"))
    assert recreated["previous_content_revision"] is None
    replay = DocumentHistory()
    assert [row for events in log for row in replay.observe(events)] == [
        first,
        second,
        third,
        fourth,
        deleted,
    ]


def test_wrong_author_and_unpaired_results_never_count(matrix):
    c, asset = matrix
    events = edit_session(c, asset.id, "a", Buffer(0), text="Revision")
    result = next(e for e in events if e["action"] == "result")
    assert list(DocumentHistory().observe([result])) == []
    forged = deepcopy(events)
    next(e for e in forged if e["action"] == "call")["trace"]["employee_id"] = "b"
    assert list(DocumentHistory().observe(forged)) == []
    assert len(list(DocumentHistory().observe(events))) == 1


def test_department_file_keeps_legacy_receipt(matrix):
    c, _ = matrix
    uid = c.projects["P001"][0]
    receipt, _ = c.execute("a", "edit_file", {"resource": uid, "text": "Note"}, "r")
    assert receipt["changed"] and "document_change" not in receipt


def test_saved_contributions_can_be_reconstructed_from_public_business_events(
    matrix, tmp_path
):
    c, asset = matrix
    space = Workspace(c)
    with Output(tmp_path, True) as output:
        for index, editor in enumerate(("a", "b")):
            slot = Slot(editor, 1, "Monday", 0, f"{10 + index}:00", "Record review.", 0)
            session = Session(c, slot, output, f"D0T{index}")
            EnterpriseTools(session, space).invoke(
                "edit_file",
                dict(
                    resource=asset.id,
                    text=f"Update by {editor}",
                    append_to_revision=str(asset.revision),
                ),
            )
            session.close()
    events = (tmp_path / "public/events.jsonl").read_text()
    assert "active_authors" not in events and "active_result_refs" not in events
    observed = DocumentHistory()
    rows = []
    for i in range(2):
        rows.extend(
            observed.observe(
                [
                    e
                    for e in map(json.loads, events.splitlines())
                    if e["trace"]["trace_id"] == f"D0T{i}"
                ]
            )
        )
    assert rows[-1]["active_authors"] == ["a", "b"]
    saved = (tmp_path / "private/document_history.jsonl").read_text()
    assert rows == list(map(json.loads, saved.splitlines()))
