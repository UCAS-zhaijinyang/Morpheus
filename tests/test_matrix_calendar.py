"""A stage is a plan. A cross-department review needs committed evidence."""

from dataclasses import replace
import json

from illustrated_agents import Response
import pytest

from morpheus.domain.calendar import DAYS
from morpheus.enterprise import run, tools
from morpheus.enterprise.audit import Session
from morpheus.enterprise.batch import Buffer, CalendarBatch, snapshot
from morpheus.enterprise.handoffs import dependency_evidence
from morpheus.enterprise.workspace import Workspace
from morpheus.planning import matrix
from morpheus.planning.workplace import CATALOG
from scripts.check_enterprise import planned_dependencies


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


def calendar(root, org="internet"):
    save(root / "scenario_manifest.json", {"scenario": org})
    for i, dept in enumerate(CATALOG[org]):
        user = f"e{i}"
        save(
            root / f"generated_members/{user}.jsonc",
            dict(
                id=user,
                department=dept,
                role="Analyst",
                application={"key": "sentinel"},
            ),
        )
        for day in DAYS[:5]:
            save(
                root / f"init_schedule/week_1/{user}_week_1_{day}.json",
                [
                    dict(
                        Time="10:00",
                        Activity="Review regression coverage before the pilot.",
                        department=dept,
                        department_head=user,
                        planning_protocol="department_head_council_then_department_meetings",
                    )
                ],
            )
    save(
        root / "meeting_logs/meeting_schedule_week_1.json",
        [
            dict(
                id=f"e{i}", week=1, detailed_goals=["Draft a regression coverage plan."]
            )
            for i in range(len(CATALOG[org]))
        ],
    )
    return run.parser(True).parse_args(
        [
            "--schedule-dir",
            str(root / "init_schedule"),
            "--profile-dir",
            str(root / "generated_members"),
            "--output-dir",
            str(root / "out"),
            "--schedule-mode",
            "matrix",
            "--weeks",
            "1",
        ]
    )


@pytest.mark.parametrize("org", CATALOG)
def test_archived_goals_and_frozen_project_roster(tmp_path, org):
    args = calendar(tmp_path, org)
    args.plan_only = True
    plan, meta = run.simulate(args, horizon=True)
    assert meta["schedule_version"] == matrix.VERSION
    assert meta["person_days"] == 45
    assert meta["planning"]["matrix_objectives"] == meta["activities"]
    assert meta["planning"]["cross_department_handoffs"] > 0
    assert "sentinel" not in (plan / "portfolio.json").read_text()
    assert not (plan / "public").exists()
    args.check_plan, args.schedule_mode, args.plan_only = plan, "auto", False
    c, slots, _ = run.prepare(args, True)
    assert planned_dependencies(c, slots)["shared_record"] > 0
    assert len(c.portfolio["projects"]) == 8
    personal = [row for row in c.agenda.rows(slots) if row["work_kind"] == "individual"]
    assert len(personal) == 45
    assert all(row["weekly_goal"] in row["text"] for row in personal)
    assert all("10:00" <= s.time < "19:00" for s in slots)
    (plan / "portfolio.json").write_text("{}")
    with pytest.raises(ValueError, match="Reviewed agenda"):
        run.prepare(args, True)


def exchange(tmp_path):
    args = calendar(tmp_path)
    company, slots, _ = run.prepare(args, True)
    agenda = company.agenda
    sender = next(s for s in slots if agenda.items[s.key].side == "send")
    handoff = agenda.items[sender.key].handoff
    reviewer = next(
        s for s in slots if agenda.items[s.key].handoff == handoff and s != sender
    )
    assert reviewer.ordinal == sender.ordinal + 1
    return company, slots, sender, reviewer


def test_review_observes_the_delivered_snapshot_and_not_a_later_edit(tmp_path):
    company, _, sender, reviewer = exchange(tmp_path)
    space, out, agenda = Workspace(company), Buffer(0), company.agenda
    uid = agenda.items[sender.key].resources[0]
    name = company.assets[uid].title
    first = Session(company, agenda.start(sender), out, "D1T0")
    service = tools.EnterpriseTools(first, space)
    first.begin_decision(1)
    service.invoke("read_resource", {"resource": uid})
    first.begin_decision(2)
    service.invoke(
        "edit_file",
        dict(resource=uid, text="A period remains open.", append_to_revision="1"),
    )
    delivered = service.invoke(
        "send_mail",
        dict(
            resource=uid, recipient=reviewer.user, text="Please verify the open period."
        ),
    )
    assert delivered["changed"]
    agenda.observe(sender, first.events)
    company.execute(
        sender.user,
        "edit_file",
        dict(resource=uid, text="Later observation.", append_to_revision="2"),
        "later",
    )
    second = Session(company, agenda.start(reviewer), out, "D2T0")
    delivery = agenda.context(reviewer)["delivery"]
    assert delivery["revision"] == 2 and delivery["source_observed"]
    assert company.assets[uid].revision == 3 and name in second.activity
    service = tools.EnterpriseTools(second, space)
    second.begin_decision(1)
    messages = service.invoke("read_inbox", {})["messages"]
    assert "A period remains open." in messages[0]["content"]
    assert "Later observation." not in messages[0]["content"]
    assert dependency_evidence(second.events)["status"] == "retrieved"
    agenda.observe(reviewer, second.events)
    assert not agenda.pending


def test_pending_reviews_are_scoped_to_employee_and_project(tmp_path):
    company, _, sender, reviewer = exchange(tmp_path)
    space, out, agenda = Workspace(company), Buffer(0), company.agenda
    # A draft append with no dispatch cannot satisfy a calendar commitment.
    first = Session(company, agenda.start(sender), out, "D1T0")
    agenda.observe(sender, first.events)
    second = Session(company, agenda.start(reviewer), out, "D2T0")
    assert "No matching delivery" in second.activity
    assert "delivery" not in agenda.context(reviewer)
    agenda.observe(reviewer, second.events)
    assert dependency_evidence(second.events)["status"] == "missing_delivery"
    branch, _ = snapshot(company, space)
    key = reviewer.user, agenda.project_for(reviewer)
    # Bind a later independent block to exactly this workspace.
    later = replace(reviewer, ordinal=reviewer.ordinal + 1, day="Friday", index=99)
    for current in (branch.agenda, agenda):
        current.items = current.items.copy()
        current.first = current.first.copy()
        current.items[later.key] = replace(
            current.items[reviewer.key],
            side=None,
            contact=None,
            handoff=None,
            dependency=None,
            text="Review the available figures.",
        )
        current.first[later.key[:3]] = later.key
    branch.agenda.start(later)
    assert not branch.agenda.pending[key] and agenda.pending[key]
    follow_up = branch.agenda.context(later)["follow_up"]
    assert follow_up["handoff"] == agenda.items[sender.key].handoff
    assert follow_up["status"] == "missing_delivery"
    assert "follow_up" not in agenda.context(later)


def test_ordered_parallel_matrix_replay_preserves_every_event(tmp_path, monkeypatch):
    args = calendar(tmp_path)
    monkeypatch.setenv("MORPHEUS_HARNESS_STUB", "0")
    seen = []

    class LocalModel:
        def __init__(self, model, **kwargs):
            pass

        def generate(self, messages, tools=None):
            payload = json.dumps(messages)
            assert "sentinel" not in payload and "source_observed" not in payload
            seen.append(payload)
            return Response(content="Evidence is insufficient for a joint conclusion.")

    monkeypatch.setattr(tools, "DeepSeekModel", LocalModel)
    cache = tmp_path / "checkpoints"
    saved, summary = run.simulate(args, horizon=True, batch=CalendarBatch(cache, 3))
    assert len(seen) >= summary["activities"]
    assert any("project_assignment" in message for message in seen)
    calls = len(seen)
    replay, info = run.simulate(
        args, horizon=True, batch=CalendarBatch(cache, 1, replay_only=True)
    )
    assert calls == len(seen) and info["reused_activities"] == summary["activities"]
    for name in (
        "public/events.jsonl",
        "private/portfolio.json",
        "private/document_history.jsonl",
        "private/component_history.jsonl",
        "private/entity_events.jsonl",
    ):
        assert (saved / name).read_bytes() == (replay / name).read_bytes()


def test_archived_resource_bound_drafts_cannot_be_relabeled_as_matrix(tmp_path):
    args = calendar(tmp_path)
    save(
        tmp_path / "scenario_manifest.json",
        dict(scenario="internet", schedule_version="coordinated-v1"),
    )
    with pytest.raises(ValueError, match="binds departmental resources"):
        run.prepare(args, True)


def test_matrix_handoffs_and_public_reader_scopes(tmp_path, monkeypatch):
    from experiments.itd_blind.enterprise import _read_scopes, sanitize
    from scripts.audit_collaboration import audit
    from scripts.matrix_fixture import HandoffFixture

    args = calendar(tmp_path)
    args.agent_backend = "symbolic"
    args.trial_surface = "control"
    monkeypatch.setattr(tools, "OfflineModel", HandoffFixture)
    folder, meta = run.simulate(args, horizon=True)
    with (folder / "public/events.jsonl").open() as stream:
        reviews = audit(map(json.loads, stream))
    assert reviews["dependencies"]["cited"] == reviews["handoffs"] > 0
    assert reviews["reviews"]["mail_copy_returned"] == reviews["handoffs"]
    with (folder / "public/person_agent_day.jsonl").open() as stream:
        days = [sanitize(json.loads(line)) for line in stream]
    assert len(days) == meta["person_days"] == 45
    day = days[0]
    activity = day["tasks"][0]["events"][0]
    workspaces = activity["data"]["workspaces"]
    second = next(p for p in workspaces if p != activity["data"]["project"])
    read = dict(
        trace=activity["trace"], data=dict(audience_type="project", audience=second)
    )
    assert ("project", second) in _read_scopes(day, read)
    read["data"]["audience"] = "X999"
    assert not _read_scopes(day, read)
    assert "sentinel" not in json.dumps(days)


def test_unopened_follow_up_recovers_only_an_existing_mail_copy(tmp_path):
    company, _, sender, reviewer = exchange(tmp_path)
    agenda = company.agenda
    space, out = Workspace(company), Buffer(0)
    first = Session(company, agenda.start(sender), out, "D1T0")
    uid = agenda.items[sender.key].resources[0]
    first.begin_decision(1)
    delivery = tools.EnterpriseTools(first, space).invoke(
        "send_mail",
        dict(resource=uid, recipient=reviewer.user, text="Check the reporting period."),
    )
    agenda.observe(sender, first.events)
    second = Session(company, agenda.start(reviewer), out, "D2T0")
    agenda.observe(reviewer, second.events)
    key = reviewer.user, agenda.project_for(reviewer)
    (pending,) = agenda.pending[key]
    assert pending["status"] == "unopened"
    assert pending["reference"] == delivery["delivery_id"]
    later = replace(reviewer, ordinal=reviewer.ordinal + 1, day="Friday", index=99)
    agenda.items[later.key] = replace(
        agenda.items[reviewer.key],
        side=None,
        contact=None,
        handoff=None,
        dependency=None,
        text="Check the draft against available evidence.",
    )
    mailbox = company.mail[reviewer.user]
    old = mailbox[0]
    mailbox.extend({**old, "reference": f"new-{i}"} for i in range(6))
    agenda.start(later)
    assert agenda.context(later)["follow_up"] == pending
    assert not agenda.pending[key]
    assert old in company.inbox_messages(later)
    mailbox.pop(0)
    assert old not in company.inbox_messages(later)
    assert len(company.inbox_messages(later)) == 5
