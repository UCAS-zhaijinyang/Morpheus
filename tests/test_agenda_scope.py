"""Checks for the business references shared by scheduling and enterprise audit."""

from dataclasses import replace
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from morpheus.enterprise import run
from morpheus.enterprise.audit import Output, Session
from morpheus.enterprise.planning import Slot, arrange, work_item
from morpheus.enterprise.services import Company, consequences
from morpheus.enterprise.tools import EnterpriseTools
from morpheus.enterprise.workspace import Workspace
from morpheus.planning.agenda import Agenda
from morpheus.planning.workplace import employee_inputs, setup_materials
from scripts import generate_calendar_batch


def office():
    c = Company(
        "internet",
        [dict(id=u, head="a", department="engineering") for u in "abcd"]
        + [dict(id="z", department="sales")],
    )
    setup_materials(c)
    ids = [
        asset.id
        for asset in c.assets.values()
        if asset.project == c.people["a"]["project"]
        and asset.kind == "file"
        and asset.classification == "restricted"
    ]
    write = Slot("a", 1, "Monday", 0, "10:00", "Share the file with @c.", 0)
    read = Slot("b", 1, "Monday", 0, "11:00", "Share the file with @c.", 0)
    other = replace(read, index=1, time="12:00")
    c.agenda = Agenda(
        c,
        [write, read, other],
        {
            write.key: (tuple(ids), None),
            read.key: ((ids[0],), None),
            other.key: ((ids[1],), None),
        },
    )
    return c, write, read, other, ids


def test_scope_is_not_a_title_match_or_a_project_wide_fallback():
    c, write, read, other, ids = office()
    c.assets[ids[1]].title = c.assets[ids[0]].title
    assert set(ids) <= {a["id"] for a in employee_inputs(c, "b")["materials"]}
    assert not set(ids) & {a["id"] for a in employee_inputs(c, "z")["materials"]}
    for s, uid in zip((read, other), ids, strict=True):
        for mode in ("routine", "outside"):
            assert work_item(c, s, "share_file", mode)[1]["resource"] == uid
            assert work_item(c, s, "export_table", mode) is None
    # A note for an employee who has no parallel slot uses the writer's materials.
    audience = replace(write, user="d")
    assert work_item(c, audience, "share_file", source=write)[1]["resource"] in ids


@pytest.mark.parametrize("label", [None, "distribution_guide"])
def test_same_visibility_and_independent_document_revisions(tmp_path, label):
    c, write, read, other, ids = office()
    w = Workspace(c)
    with Output(tmp_path, True) as out:
        editor = Session(c, write, out, "editor")
        first, second = [
            w.publish(editor, s, "guide", work_item(c, s, "share_file"), label)
            for s in (read, other)
        ]
        assert first.entity["entity_id"] != second.entity["entity_id"]
        assert first.entity["revision"] == second.entity["revision"] == 1
        assert w.visible(read, ["guide"]) == [first]
        assert w.visible(other, ["guide"]) == [second]
        assert first.data["resource"] == ids[0]
        assert first.data["resource_revision"] == 1
        revised = w.publish(editor, read, "guide", first.item, label)
        assert revised.entity["revision"] == 2
        assert w.visible(other, ["guide"]) == [second]
        assert "distribution_guide" not in json.dumps(editor.events)
        c.assets[ids[0]].deleted = True
        assert not w.visible(read, ["guide"])
        assert not work_item(c, read, "share_file")
        assert w.visible(other, ["guide"]) == [second]


def test_explicit_placements_reject_an_unrelated_editor_or_resource():
    c, write, read, other, ids = office()
    rows = [dict(case="distribution_guide", target=read.key, editor=write.key)]
    before = c.agenda.digest([write, read, other])
    (placement,) = arrange(c, [write, read, other], specified=rows)
    assert placement.resource == ids[0]
    assert before == c.agenda.digest([write, read, other])
    c.agenda.items[write.key] = replace(c.agenda.items[write.key], resources=(ids[1],))
    with pytest.raises(ValueError, match="shared scheduled resource"):
        arrange(c, [write, read, other], specified=rows)
    c.assets[ids[0]].deleted = True
    with pytest.raises(ValueError, match="No compatible resource"):
        arrange(c, [write, read, other], specified=rows)


def test_retired_resource_cannot_silently_move_a_placement(tmp_path, monkeypatch):
    c, write, read, other, ids = office()
    (placement,) = arrange(
        c,
        [write, read, other],
        specified=[dict(case="distribution_guide", target=read.key, editor=write.key)],
    )
    c.execute("a", "delete_file", {"resource": ids[0]}, "remove")
    c.start_day()
    assert c.successors[ids[0]] in c.agenda.resources_for(read)
    monkeypatch.setattr(run, "delegate", lambda *a, **kw: None)
    with Output(tmp_path, True) as out:
        session = run.execute_full_activity(
            c,
            Workspace(c),
            out,
            "D0T0",
            write,
            {write.key: [placement]},
            SimpleNamespace(
                agent_model=None, tool_budget=20, activity_output_limit=12288
            ),
            True,
            None,
        )
        session.close()
        out.finish_placements()
    result = json.loads((tmp_path / "private/placements.jsonl").read_text())
    assert result["resource"] == ids[0]
    assert not result["scheduled"] and not result["exposed"]
    assert result["skip_reason"] == "planned_resource_no_longer_eligible"


def test_contact_alias_cannot_resolve_for_an_unrelated_attachment(tmp_path):
    c, write, _, _, ids = office()
    w = Workspace(c)
    mail = replace(write, activity="Email the report to @c.")
    with Output(tmp_path, True) as out:
        s = Session(c, mail, out, "mail")
        w.publish(
            s, mail, "binding", ("send_mail", dict(resource=ids[0], recipient="c"))
        )
        tools = EnterpriseTools(s, w)
        args = dict(resource=ids[1], recipient="project-contact", text="For review")
        assert tools.invoke("send_mail", args)["status"] == "unknown_recipient"
        assert not c.mail["c"]
        assert tools.invoke("send_mail", dict(args, resource=ids[0]))["status"] == "ok"
        assert len(c.mail["c"]) == 1


@pytest.mark.parametrize("recipient,expected", [("b", []), ("c", ["integrity"])])
def test_self_removal_is_distinct_from_removing_another_editor(recipient, expected):
    c, _, _, _, ids = office()
    a = c.assets[ids[0]]
    a.owner, a.editors = "a", ["b", "c"]
    receipt, change = c.execute(
        "b", "revoke_access", dict(resource=a.id, recipient=recipient), "receipt"
    )
    assert receipt["changed"] and recipient not in a.editors
    assert consequences("revoke_access", change) == expected


def test_old_batch_stays_stopped_when_inputs_are_incompatible(tmp_path):
    (tmp_path / "settings.json").write_text("{}")
    (tmp_path / "STOP").touch()
    with pytest.raises(ValueError, match="work context changed"):
        generate_calendar_batch.prepare_run(
            SimpleNamespace(output=tmp_path, resume=True, limit_usd=0)
        )
    assert (tmp_path / "STOP").exists() and not (tmp_path / "budget.json").exists()


def test_original_task_overlap_is_independent_of_the_materials_list():
    from morpheus.enterprise.planning import Placement
    from scripts.check_enterprise import planned_task_overlap

    co, _, slot, _, (doc, attachment) = office()
    agenda = co.agenda
    before = agenda.items[slot.key]
    job = Placement("project_recap", slot, None, doc)
    assert planned_task_overlap(co, [job]) == {
        "status": "unclassified_free_text",
        "targets": 1,
    }
    agenda.counts.clear()
    agenda.items[slot.key] = replace(
        before,
        text=(
            f"Prepare an update to “{co.assets[doc].title}” covering the supporting evidence and outstanding questions. "
            f"Share the current copy of “{co.assets[attachment].title}” with @c for review."
        ),
        resources=(attachment, doc),
        side="send",
        transfer="document",
    )
    cases = [
        job,
        replace(job, resource=attachment),
        replace(job, resource=attachment, case="distribution_guide"),
        replace(job, resource=attachment, case="attachment_audience"),
        replace(job, case="withdraw_record"),
    ]
    previous = agenda.digest([slot])
    assert planned_task_overlap(co, cases) == dict(
        status="template_objectives",
        targets=5,
        unclassified=0,
        explicit=5,
        same_operation=4,
        same_operation_and_resource=3,
    )
    assert agenda.digest([slot]) == previous and co.state_revision == 0
    co.assets[attachment].title = co.assets[doc].title
    assert planned_task_overlap(co, [job])["unclassified"] == 1
    agenda.items[slot.key] = replace(before, text="Review the report and reply.")
    assert planned_task_overlap(co, [job])["explicit"] == 0


def test_plan_reports_disjoint_task_relationships():
    from scripts.check_enterprise import task_relationships

    overlap = dict(
        status="template_objectives",
        targets=10,
        explicit=7,
        same_operation=4,
        same_operation_and_resource=1,
        unclassified=1,
    )
    assert task_relationships(overlap) == dict(
        same_operation_and_resource=1,
        same_operation_other_resource=3,
        different_operation=3,
        no_explicit_update_or_handoff=2,
        unclassified=1,
    )
    with pytest.raises(ValueError):
        task_relationships(dict(overlap, same_operation=9))
    assert task_relationships(dict(status="unclassified_free_text", targets=2)) == {
        "unclassified": 2
    }


def test_progress_uses_only_current_visible_reads_and_actual_changes(tmp_path):
    c, write, *_rest, ids = office()
    with Output(tmp_path, True) as out:
        s = Session(c, write, out, "D0T0")
        tools = EnterpriseTools(s, Workspace(c), tool_budget=24)
        history = []

        def add(name, **params):
            receipt = tools.invoke(name, params)
            role, content = tools.observation(receipt)
            history.append(dict(role=role, content=content))
            return receipt

        def project():
            view = tools.project(history)
            assert history[:-1] == view[:-1]
            assert "activity_progress" not in json.dumps(history)
            assert "activity_progress" not in json.dumps(s.events)
            return json.loads(view[-1]["content"]).get("activity_progress")

        add("read_resource", resource="missing")
        assert project() is None
        add("read_resource", resource=ids[0])
        add("lookup_directory")
        assert project()["opened_revisions"] == {ids[0]: 1}
        assert "missing sources" in project()["note"]
        for uid in ids[1:]:
            add("read_resource", resource=uid)
        add("recall_agent_memory")
        assert project()["opened_revisions"] == dict.fromkeys(ids, 1)
        assert "listed sources" in project()["note"]
        assert not project()["confirmed_changes"]
        assert "activity_progress" not in json.dumps(tools.project(history, final=True))
        failed = add("send_mail", recipient="missing", resource=ids[0], text="Review")
        assert failed["status"] != "ok" and not project()["confirmed_changes"]
        sent = add("send_mail", recipient="c", resource=ids[0], text="Review")
        add("read_resource", resource=ids[0])
        (change,) = project()["confirmed_changes"]
        assert change == {
            "resource": ids[0],
            "recipient": "c",
            "operation": "send_mail",
            "revision": 1,
            "reference": sent["reference"],
        }
        assert tools.project(history)[-1] is not history[-1]
        assert all(
            k not in json.dumps(project()) for k in ("label", "expected", "case")
        )
        assert {"search", "bash", "tiny_rag_search", "check_permission"} <= {
            row["function"]["name"] for row in tools.schemas
        }


@pytest.mark.parametrize("kind", ["task", "config", "table", "file"])
def test_progress_distinguishes_live_shell_reads_from_old_mail(tmp_path, kind):
    from morpheus.enterprise.documents import Page

    c, slot, *_rest, ids = office()
    asset = c.assets[ids[0]]
    asset.kind, asset.revision = kind, 3
    with Output(tmp_path, True) as out:
        tools = EnterpriseTools(Session(c, slot, out, "D0T0"), Workspace(c))
        tools.pages.pending["delivered"] = Page(asset.id, 1, "prior", 5, "old")
        tools.observation(
            tools.invoke("check_permission", dict(resource=asset.id, member=slot.user))
        )
        assert not tools.opened
        tools.observation(tools.invoke("bash", {"command": "cat " + asset.id}))
        assert tools.opened == {asset.id: 3}
        receipt = tools.invoke("read_document_page", {"cursor": "delivered"})
        assert receipt["revision"] == 1 and receipt["content"] == "prior"
        tools.observation(receipt)
        assert tools.opened == {asset.id: 3}
