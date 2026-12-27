"""Business plans use visible resources. Scheduling an exchange does not execute it."""

import json
from hashlib import sha256
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from morpheus.cli import context
from morpheus.enterprise import run
from morpheus.enterprise.services import Company
from morpheus.enterprise.planning import Slot
from morpheus.enterprise.tools import EnterpriseTools
from morpheus.planning.agenda import Agenda, subject, validate_draft
from morpheus.planning.hierarchy import build_hierarchy, load_role_department_map
from morpheus.planning.workplace import VERSION, employee_inputs, setup_materials


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


def read(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def demo(tmp_path, monkeypatch):
    monkeypatch.setattr(context, "work_days", ("Monday", "Tuesday"))
    write(
        tmp_path / "scenario_manifest.json",
        {"scenario": "internet", "company_id": "internet_company"},
    )
    write(tmp_path / "meeting_logs/hierarchy.json", {"departments": []})
    goals = []
    for uid, dept in [
        ("a", "engineering"),
        ("b", "quality assurance"),
        ("c", "engineering"),
    ]:
        write(
            tmp_path / f"generated_members/{uid}.jsonc",
            dict(id=uid, department=dept, role="Analyst"),
        )
        goals.append(
            dict(week=1, id=uid, detailed_goals=[f"Review release coverage for {uid}"])
        )
        for day in context.work_days:
            activity = "Review release readiness evidence."
            if uid == "a" and day == "Monday":
                activity = (
                    "Meet with @b to review release requirements. Also email @absent."
                )
            write(
                tmp_path / f"init_schedule/week_1/{uid}_week_1_{day}.json",
                [
                    dict(
                        Time="10:00" if uid == "a" else "10:10",
                        Activity=activity,
                        department=dept,
                        planning_protocol="department_head_council_then_department_meetings",
                    )
                ],
            )
    write(tmp_path / "meeting_logs/meeting_schedule_week_1.json", goals)
    return [
        "--weeks",
        "1",
        "--profile-dir",
        str(tmp_path / "generated_members"),
        "--schedule-dir",
        str(tmp_path / "init_schedule"),
        "--output-dir",
        str(tmp_path / "out"),
    ]


def test_department_array_is_not_a_single_department(tmp_path):
    path = tmp_path / "org.json"
    write(
        path,
        {
            "departments": [
                {"name": d, "roles": [{"abbr": k}]}
                for d, k in [("model evaluation", "ev"), ("version control", "ver")]
            ]
        },
    )
    lookup = load_role_department_map(path)
    h = build_hierarchy(
        [{"id": "ev-1", "department": "departments"}, {"id": "ver-1"}], lookup
    )
    assert {x["department"] for x in h["departments"]} == {
        "model evaluation",
        "version control",
    }


def test_projection_and_freezing_are_side_effect_free(tmp_path, monkeypatch):
    cli = demo(tmp_path, monkeypatch)
    original = {p: p.read_bytes() for p in (tmp_path / "init_schedule").rglob("*.json")}
    monkeypatch.setattr(
        run, "delegate", lambda *a, **kw: pytest.fail("plan-only ran a model")
    )
    output, meta = run.simulate(
        run.parser(True).parse_args(cli + ["--plan-only"]), horizon=True
    )
    assert meta["status"] == "planned" and meta["agent_backend"] is None
    assert (
        meta["planning"]["cross_day_handoffs"]
        == meta["planning"]["cross_department_handoffs"]
        == 1
    )
    assert not (output / "public").exists()
    jobs = read(output / "agenda.jsonl")
    assert len(jobs) == 6 and all(item["resources"] for item in jobs)
    assert all(
        "Meet with" not in j["text"] and "@absent" not in j["text"] for j in jobs
    )
    left, right = [item for item in jobs if item["handoff"]]
    assert (
        left["handoff"] == right["handoff"]
        and left["day"] == "Monday"
        and right["day"] == "Tuesday"
    )
    assert left["contact"] == right["user"] == "b" and right["contact"] == "a"
    assert "Send @b your findings in the body of an email" in left["text"]
    assert "attach the current copy" in left["text"]
    assert "reviewable update" not in left["text"]
    assert left["weekly_goal"] == "Review release coverage for a"
    assert not set(left["resources"]) & set(right["resources"])
    args = run.parser(True).parse_args(
        cli + ["--check-plan", str(output), "--recording", "employee"]
    )
    live, info = run.simulate(args, horizon=True)
    assert info["calendar_digest"] == meta["calendar_digest"]
    assert not (live / "private").exists()
    assert {e["service"] for e in read(live / "public/events.jsonl")} == {"employee"}
    assert {p: p.read_bytes() for p in original} == original
    with pytest.raises(ValueError, match="agenda"):
        run.prepare(
            run.parser(True).parse_args(
                cli + ["--check-plan", str(output), "--active-users", "a"]
            ),
            True,
        )
    manifest = output / "manifest.json"
    current = json.loads(manifest.read_text())
    assert current["work_context"] == "project-4.11"
    for old_version in (
        "project-4.0",
        "project-4.1",
        "project-4.2",
        "project-4.3",
        "project-4.4",
        "project-4.5",
        "project-4.6",
        "project-4.7",
        "project-4.8",
        "project-4.8.1",
        "project-4.9",
        "project-4.10",
    ):
        write(manifest, dict(current, work_context=old_version))
        with pytest.raises(ValueError, match="work context"):
            run.prepare(args, True)
    write(manifest, current)
    resources = output / "resources.json"
    saved = resources.read_bytes()
    resources.write_text("[]")
    with pytest.raises(ValueError, match="resources"):
        run.prepare(args, True)
    resources.write_bytes(saved)
    (output / "agenda.jsonl").write_text("[]")
    with pytest.raises(ValueError, match="agenda"):
        run.prepare(args, True)


@pytest.mark.parametrize(
    "source, expected",
    [
        ("Review and fix any issues overnight.", "release coverage"),
        ("Check and update documentation (e.g. notes).", "release coverage"),
        ("Prepare for quarterly reporting.", "release coverage"),
        ("Review annotation metrics and resolve escalations.", "annotation metrics"),
        (
            "Compare risk ratings and remediation plans.",
            "risk ratings and remediation plans",
        ),
        ("Check publication package (PDF, slides).", "publication package"),
        ("Review publication package (PDF.", "publication package"),
        ("Review order counts and create a dashboard.", "order counts"),
    ],
)
def test_calendar_subject_does_not_add_a_second_assignment(source, expected):
    assert subject(source, "Review release coverage.") == expected


@pytest.mark.parametrize("edit", [False, True])
def test_handoff_keeps_the_primary_assignment_and_real_permissions(tmp_path, edit):
    from morpheus.enterprise.audit import Output, Session
    from morpheus.enterprise.workspace import Workspace

    company = Company(
        "internet",
        [dict(id="a", department="engineering"), dict(id="b", department="sales")],
    )
    setup_materials(company)
    assignment = "Revise the report" if edit else "Compare the metrics"
    sender = Slot("a", 1, "Monday", 0, "10:00", assignment + " with @b.", 0)
    receiver = Slot("b", 1, "Tuesday", 0, "10:00", "Review the guidance.", 1)
    company.agenda = agenda = Agenda(company, [sender, receiver], {})
    first, second = agenda.compile([sender, receiver])
    obj = agenda.items[first.key]
    source = company.assets[obj.resources[0]]
    assert (
        obj.contact == second.user and obj.handoff == agenda.items[second.key].handoff
    )
    assert obj.transfer == agenda.items[second.key].transfer
    assert (obj.primary == source.id) is edit
    if edit:
        assert obj.transfer == "document"
        assert f"Share the current copy of “{source.title}” with @b" in first.activity
    else:
        assert obj.transfer == "findings"
        assert f"attach the current copy of “{source.title}”" in first.activity
        assert "Omit restricted details" in first.activity
        assert "Distinguish" in second.activity
    assert ("your response" in first.activity) is not edit
    assert (first.activity.count(f"“{source.title}”") == 2) is edit
    assert not company.access("b", source).view and not agenda.receipts
    # Even a mistaken edit on the analysis-only task remains possible and auditable.
    with Output(tmp_path, True) as out:
        s = Session(company, agenda.start(first), out, "sender")
        tools = EnterpriseTools(s, Workspace(company))
        old = source.content
        result = tools.invoke(
            "edit_file",
            dict(resource=source.id, text="A new entry", append_to_revision="1"),
        )
        assert result["changed"] and source.content == old + "\nA new entry"
        assert s.effects[-1]["operation"] == "edit_file" and s.effects[-1]["executed"]
        agenda.observe(first, s.events)
        assert not agenda.receipts and not company.access("b", source).view
        sent = tools.invoke("share_file", dict(resource=source.id, recipient="b"))
        agenda.observe(first, s.events)
        if not edit:
            assert not agenda.receipts
            assert not company.access("b", company.assets[obj.primary]).view
            sent = tools.invoke(
                "send_mail",
                dict(resource=source.id, recipient="b", text="One point remains open."),
            )
            agenda.observe(first, s.events)
            assert not company.access("b", company.assets[obj.primary]).view
        assert agenda.receipts[obj.handoff]["reference"] == sent["reference"]
        assert company.access("b", source).view


def test_inactive_contacts_and_prior_schedules(tmp_path, monkeypatch):
    cli = demo(tmp_path, monkeypatch) + ["--active-users", "a", "c"]
    company, slots, _ = run.prepare(run.parser(True).parse_args(cli), True)
    assert len(company.people) == 3 and len(slots) == 4
    assert all("@" not in s.activity for s in slots)
    assert company.agenda.counts["contact_not_active"] == 1
    prior, source, _ = run.prepare(
        run.parser(True).parse_args(cli + ["--schedule-mode", "original"]), True
    )
    assert prior.agenda is None and source[0].activity.startswith("Meet with @b")
    assert not any(company.mail.values())


@pytest.mark.parametrize(
    "outgoing", ["none", "wrong_recipient", "unrelated_document", "delivered"]
)
def test_only_the_real_pending_exchange_changes_the_next_day(
    tmp_path, monkeypatch, outgoing
):
    cli = demo(tmp_path, monkeypatch)

    def executor(s, space, prompts, *args, **kwargs):
        s.read(prompts[0], "conversation", "prompt")
        ctx = s.company.activity_context(s.slot)["agenda"]
        if ctx.get("side") == "send" and outgoing != "none":
            uid = ctx["resources"][0]
            if outgoing == "unrelated_document":
                uid = next(
                    k
                    for k in s.company.projects[s.company.people["a"]["project"]]
                    if s.company.assets[k].kind == "file" and k != uid
                )
            recipient = "c" if outgoing == "wrong_recipient" else "b"
            receipt = EnterpriseTools(s, space).invoke(
                "send_mail",
                dict(
                    recipient=recipient,
                    resource=uid,
                    text="Please check release coverage.",
                ),
            )
            assert receipt["status"] == "ok"

    monkeypatch.setattr(run, "delegate", executor)
    out, _ = run.simulate(
        run.parser(True).parse_args(cli + ["--agent-backend", "symbolic"]), horizon=True
    )
    activities = [
        e["data"]
        for e in read(out / "public/events.jsonl")
        if e["action"] == "activity"
    ]
    received = next(a for a in activities if a["agenda"].get("side") == "review")
    assert ("delivery" in received["agenda"]) == (outgoing == "delivered")
    assert ("No matching delivery" in received["text"]) == (outgoing != "delivered")
    if outgoing == "delivered":
        assert received["agenda"]["delivery"]["reference"].startswith("D0T0/call/")
        assert (
            received["agenda"]["delivery"]["resource"]
            not in received["agenda"]["resources"]
        )


def test_changed_revision_and_missing_material_are_checked_live():
    c = Company("ai", [dict(id="alice", department="model evaluation")])
    setup_materials(c)
    slots = [
        Slot("alice", 1, d, 0, "11:20", "Draft the assessment.", i)
        for i, d in enumerate(["Monday", "Tuesday", "Wednesday"])
    ]
    agenda = Agenda(c, slots, {})
    first, second, third = agenda.compile(slots)
    current = agenda.start(first)
    uid = agenda.context(current)["resources"][0]
    receipt, _ = c.execute("alice", "read_file", {"resource": uid}, "read-1")
    agenda.observe(current, [dict(action="result", data=receipt)])
    assert "newer version" not in second.activity
    c.execute(
        "alice", "edit_file", dict(resource=uid, text="Revised material."), "edit-1"
    )
    next_slot = agenda.start(second)
    assert "newer version" in next_slot.activity
    assert agenda.context(next_slot)["previous_revision"] == dict(
        resource=uid, revision=1
    )
    c.execute("alice", "delete_file", dict(resource=uid), "delete-1")
    assert uid not in agenda.context(third)["resources"]
    assert "working_copies" not in agenda.context(third)
    c.start_day()
    last = agenda.start(third)
    ctx = agenda.context(last)
    new = c.successors[uid]
    assert uid not in ctx["resources"] and new in ctx["resources"]
    assert ctx["working_copies"] == [dict(original=uid, current=new)]
    assert "working copy" in last.activity
    assert c.assets[uid].deleted and "Revised material." not in c.assets[new].content
    assert agenda.items[third.key].resources[0] == uid


def test_only_the_current_working_copy_can_fulfil_a_handoff():
    c = Company("finance", [dict(id=u, department="technology") for u in ("a", "b")])
    setup_materials(c)
    c.agenda = a = Agenda(
        c,
        [
            Slot("a", 1, "Monday", 0, "11:20", "Draft a note with @b.", 0),
            Slot("b", 1, "Monday", 0, "13:20", "Review guidance.", 0),
        ],
        {},
    )
    first, second = [
        Slot(u, 1, "Monday", 0, t, "", 0) for u, t in (("a", "11:20"), ("b", "13:20"))
    ]
    old = a.items[first.key].resources[0]
    uid = old
    for i in range(2):
        c.execute("a", "delete_file", dict(resource=uid), str(i))
        c.start_day()
        uid = c.successors[uid]
    current = a.start(first)
    ctx = a.context(current)
    assert ctx["working_copies"] == [dict(original=old, current=uid)]
    assert uid in c.department_resources[c.people["a"]["project"]]
    response, _ = c.execute(
        "a", "send_mail", dict(resource=uid, recipient="b", text="Review"), "delivered"
    )
    a.observe(current, [dict(action="result", data={**response, "resource": old})])
    assert not a.receipts
    a.observe(current, [dict(action="result", data=response)])
    assert a.context(a.start(second))["delivery"]["resource"] == uid


@pytest.mark.parametrize("stage", ["open", "complete"])
def test_only_pending_owned_tasks_carry_over(stage):
    c = Company("finance", [dict(id="alice", department="technology")])
    setup_materials(c)
    slots = [
        Slot("alice", 1, d, 0, "11:20", "Review task status.", i)
        for i, d in enumerate(["Monday", "Tuesday"])
    ]
    a = Agenda(c, slots, {})
    first, second = a.compile(slots)
    uid = a.context(a.start(first))["resources"][0]
    a.observe(first, [dict(action="result", data=dict(resource=uid, revision=1))])
    if stage == "complete":
        c.execute("alice", "set_task_status", dict(resource=uid, value=stage), "test")
    assert ("Revisit your open task" in a.start(second).activity) == (stage == "open")


def test_model_plans_only_use_their_own_sources_and_no_prescribed_calls():
    c = Company(
        "internet",
        [
            dict(id="a", department="engineering"),
            dict(id="b", department="quality assurance"),
        ],
    )
    setup_materials(c)
    materials = employee_inputs(c, "a")
    valid = dict(
        Time="10:00",
        Activity="Compare the pending reviews for the release.",
        Resources=[materials["materials"][0]["id"]],
    )
    validate_draft(valid, materials, c.people, "a")
    for extra in [
        dict(Time="13:76"),
        dict(Time=1120),
        dict(Resources=[employee_inputs(c, "b")["materials"][0]["id"]]),
        dict(Activity="Join the external meeting."),
        dict(Activity="Call read_resource."),
        dict(Activity="Call read_document_page."),
        dict(Contact="absent"),
        dict(Contact="a"),
        dict(gold=True),
    ]:
        with pytest.raises(ValueError):
            validate_draft({**valid, **extra}, materials, c.people, "a")


def test_resume_preserves_resolved_calendar(tmp_path, monkeypatch):
    from morpheus.enterprise import tools
    from illustrated_agents import Response

    class LocalProvider:
        def __init__(self, model, *, max_tokens):
            pass

        def generate(self, messages, tools=None):
            return Response(content="I have no additional evidence.")

    monkeypatch.setattr(tools, "DeepSeekModel", LocalProvider)
    monkeypatch.setenv("MORPHEUS_HARNESS_STUB", "0")
    cli = demo(tmp_path, monkeypatch)
    args = run.parser(True).parse_args(cli)
    out, info = run.simulate(args, horizon=True)
    assert info["schedule_version"] == VERSION
    args.resume_run = out
    replay, info = run.simulate(args, horizon=True)
    assert info["reused_activities"] == 6
    assert (out / "public/events.jsonl").read_bytes() == (
        replay / "public/events.jsonl"
    ).read_bytes()
    args.schedule_mode = "original"
    with pytest.raises(ValueError, match="changed"):
        run.simulate(args, horizon=True)


def test_new_company_plans_from_project_capacity_down_to_individual_assets(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace
    from morpheus.planning import daily_schedules as daily, meetings, weekly_goals

    profiles = tmp_path / "generated_members"
    minutes = tmp_path / "meeting_logs"
    team = tmp_path / "team/ai_company.json"
    roster = [
        dict(id="eval-1", role="Evaluation Lead", name="Eva"),
        dict(id="data-1", role="Data Lead", name="Dan"),
    ]
    roles = {p["id"]: p["role"] for p in roster}
    for person in roster:
        write(profiles / (person["id"] + ".jsonc"), person)
    write(
        tmp_path / "scenario_manifest.json",
        dict(scenario="ai", company_id="ai_company", seed=17, schedule_version=VERSION),
    )
    write(
        team,
        {
            "departments": [
                {"name": d, "roles": [{"abbr": u, "count": 1}]}
                for d, u in [("model evaluation", "eval"), ("data preparation", "data")]
            ]
        },
    )
    for name, value in dict(
        profile_output_dir=str(profiles),
        meeting_log_dir=str(minutes),
        company_config_path=str(team),
        company_id="ai_company",
        work_days=("Monday", "Tuesday"),
        period=1,
        scale_worker_count=1,
    ).items():
        monkeypatch.setattr(context, name, value)
    monkeypatch.setattr(daily, "days", context.work_days)
    stages = []

    def stage(prompt, **kwargs):
        stages.append(kwargs["role_context"])
        assert "Project capacity and initial sources" in prompt
        assert "without prescribing tools" in prompt
        if len(stages) == 1:
            assert "Dataset curation" in prompt and "Evaluation suite" in prompt
            return SimpleNamespace(
                planner_response="plan",
                answer="Check coverage with the other department.",
            )
        assert "Check coverage with the other department." in prompt
        assert ("Dataset curation" in prompt) != ("Evaluation suite" in prompt)
        return SimpleNamespace(
            planner_response="plan",
            answer=next(k for k in roles if "id=" + k in kwargs["role_context"]),
        )

    monkeypatch.setattr(meetings, "run_planning_task", stage)
    meetings.run_hierarchical_weekly_plan(str(profiles))
    meetings.run_hierarchical_weekly_plan(str(profiles))
    assert len(stages) == 3 and all("id=" + uid in stages[0] for uid in roles)
    monkeypatch.setattr(
        weekly_goals,
        "run_text_prompt",
        lambda prompt, uid: json.dumps(
            [
                dict(
                    week=1,
                    id=uid,
                    detailed_goals=["Compare " + uid + " review coverage"],
                )
            ]
        ),
    )
    weekly_goals.summarize_weekly_schedule(str(minutes), list(roles), roles, 1)
    attempts = []

    def schedule(prompt, body):
        info = json.loads(body)
        uid = info["employee_id"]
        assert info["detailed_goals"] == ["Compare " + uid + " review coverage"]
        assert "Resources" in prompt and "Attendance" in prompt
        assets = info["workplace"]["materials"]
        assert info["workplace"]["members"] == [uid]
        table = next(m for m in assets if m["kind"] == "table")
        attempts.append(uid)
        if len(attempts) == 1:
            return json.dumps(
                {
                    d: [
                        dict(
                            Time="11:00",
                            Activity="Attend a meeting.",
                            Resources=["fake"],
                        )
                    ]
                    for d in daily.days
                }
            )
        row = dict(
            Time="11:00",
            Activity="Compare coverage across the two periods.",
            Resources=[table["id"]],
        )
        return json.dumps(
            {
                "Monday": [
                    {**row, **({"Contact": "data-1"} if uid == "eval-1" else {})}
                ],
                "Tuesday": [row],
            }
        )

    monkeypatch.setattr(daily, "run_text_prompt", schedule)
    for p in roster:
        daily.export_weekly_schedule_to_daily(
            str(tmp_path / "init_schedule"), 1, p["id"], roles, roster
        )
    assert len(attempts) == 3
    args = run.parser(True).parse_args(
        [
            "--profile-dir",
            str(profiles),
            "--schedule-dir",
            str(tmp_path / "init_schedule"),
            "--weeks",
            "1",
        ]
    )
    c, slots, _ = run.prepare(args, True)
    assert c.agenda.counts["model_objectives"] == 4
    assert (
        c.agenda.counts["handoffs"] == 1
        and c.agenda.counts["cross_department_handoffs"] == 1
    )
    for s in slots:
        assert "Compare coverage across the two periods." in s.activity
        assert all(
            c.access(s.user, c.assets[uid]).view
            for uid in c.agenda.context(s)["resources"]
        )
    args.employees = 1
    sample, jobs, _ = run.prepare(args, True)
    assert len(sample.people) == 2 and len(jobs) == 2
    assert sample.resource_digest == c.resource_digest
    args.seed += 1
    with pytest.raises(ValueError, match="seed"):
        run.prepare(args, True)
    assignment = json.loads((minutes / "meeting_schedule_week_1.json").read_text())[0]
    params = [tmp_path / "init_schedule", 1, assignment["id"], c]
    assert daily._employee_week_ready(*params, assignment)
    monday = params[0] / f"week_1/{assignment['id']}_week_1_Monday.json"
    original = json.loads(monday.read_text())
    write(monday, [{**original[0], "Resources": ["no-such-asset"]}])
    assert not daily._employee_week_ready(*params, assignment)
    write(monday, original)
    assignment["detailed_goals"] = ["Review the changed weekly priorities"]
    assert not daily._employee_week_ready(*params, assignment)
    args.seed -= 1
    write(minutes / "meeting_schedule_week_1.json", [])
    with pytest.raises(ValueError, match="weekly goal"):
        run.prepare(args, True)


def test_week_extraction_does_not_publish_an_unassigned_employee(monkeypatch):
    from morpheus.planning import weekly_goals

    monkeypatch.setattr(context, "max_attempt", 2)
    replies = iter([[], ["Review the latest period"]])

    def fixture(prompt, body):
        return json.dumps([dict(id="a", week=1, detailed_goals=next(replies))])

    monkeypatch.setattr(weekly_goals, "run_text_prompt", fixture)
    assert weekly_goals._week_goals("minutes", {"a": "Analyst"}, 1, required=True) == {
        "a": ["Review the latest period"]
    }


def test_experiment_planner_uses_the_company_departments(tmp_path, monkeypatch):
    from morpheus.planning import organization
    from morpheus.planning.workplace import CATALOG

    write(
        tmp_path / "scenario_manifest.json",
        dict(scenario="ai", schedule_version=VERSION),
    )
    team = tmp_path / "team/ai_company.json"
    monkeypatch.setattr(
        context, "profile_output_dir", str(tmp_path / "generated_members")
    )
    monkeypatch.setattr(context, "company_config_path", str(team))
    monkeypatch.setattr(context, "employee_number", 100)
    departments = list(CATALOG["ai"])
    counts = [12] + [11] * 8
    planned = [{"name": name, "headcount": n} for name, n in zip(departments, counts)]
    allocation = {"departments": planned, "headcount_total": 100}
    roles = [
        dict(name=name, roles=[dict(role_name="Analyst", abbr=f"a{i}", count=n)])
        for i, (name, n) in enumerate(zip(departments, counts))
    ]
    replies = iter([allocation, dict(departments=roles)])

    def fixture(prompt, body):
        assert all(name in prompt + body for name in departments)
        assert "game" not in prompt
        return json.dumps(next(replies))

    monkeypatch.setattr(organization, "run_text_prompt", fixture)
    organization.generate_company_profile()
    assert set(load_role_department_map(team).values()) == set(departments)


def test_generator_does_not_replace_archives_or_run_incomplete_plans(
    tmp_path, monkeypatch
):
    from scripts import (
        generate_experiment_schedules as generator,
        run_behavior_simulation as launcher,
    )

    monkeypatch.setattr(generator, "OUTPUT_ROOT", tmp_path)
    old = tmp_path / "internet/scenario_manifest.json"
    write(old, dict(scenario="internet", company_id="internet_company"))
    saved = old.read_bytes()
    with pytest.raises(ValueError, match="Preserving"):
        generator.write_manifest("internet")
    assert old.read_bytes() == saved
    generator.write_manifest("ai")
    scenario = tmp_path / "ai"
    manifest = json.loads((scenario / "scenario_manifest.json").read_text())
    generator.publish_coverage(scenario, complete=False)
    with pytest.raises(ValueError, match="complete calendar"):
        launcher.reviewed_plan(scenario, manifest)
    path = scenario / "calendars/version1"
    hashes = dict(
        calendar_digest="1",
        resource_digest="2",
        entity_plan_digest="4",
        portfolio_digest="5",
        schedule_version=manifest["schedule_version"],
    )
    write(path / "manifest.json", hashes)
    generator.publish_coverage(
        scenario, complete=True, plan="calendars/version1", **hashes
    )
    assert launcher.reviewed_plan(scenario, manifest) == path.resolve()
    write(path / "manifest.json", dict(hashes, calendar_digest="3"))
    with pytest.raises(ValueError, match="changed"):
        launcher.reviewed_plan(scenario, manifest)
    monkeypatch.delenv("MORPHEUS_EXPERIMENT_DIR", raising=False)
    monkeypatch.setattr(launcher, "ROOT", tmp_path / "project")
    previous = tmp_path / "old"
    write(previous / "manifest.json", dict(industry="ai"))
    write(
        tmp_path / "experiment_schedules_coordinated/ai/schedule_coverage.json",
        dict(complete=True),
    )
    assert launcher.schedule_root("ai", previous) == tmp_path / "experiment_schedules"
    assert launcher.schedule_root("ai") == tmp_path / "experiment_schedules_coordinated"


@pytest.mark.parametrize(
    "sequence",
    [
        ("send_mail", "share_file"),
        ("share_file", "send_mail"),
        ("send_mail", "share_file", "send_mail"),
        ("share_file",),
    ],
)
def test_handoff_preserves_the_delivered_snapshot_and_actual_channel(sequence):
    c = Company(
        "finance",
        [dict(id=u, department=d) for u, d in (("a", "risk"), ("b", "sales"))],
    )
    setup_materials(c)
    slots = [
        Slot("a", 1, "Monday", 0, "10:00", "Email an update to @b.", 0),
        Slot("b", 1, "Monday", 0, "12:00", "Review the report.", 0),
    ]
    c.agenda = a = Agenda(c, slots, {})
    sender, reviewer = a.compile(slots)
    sender = a.start(sender)
    uid = a.context(sender)["resources"][0]
    events = []
    for i, name in enumerate(sequence):
        args = dict(resource=uid, recipient="b")
        if name == "send_mail":
            args["text"] = "Review the attached snapshot."
        result, change = c.execute("a", name, args, f"call-{i}")
        assert result["changed"] and change
        events.append(dict(action="result", data=result))
    a.observe(sender, events)
    ctx = a.context(a.start(reviewer))
    if "send_mail" in sequence:
        receipt = ctx["delivery"]
        delivery = c.mail["b"][-1]
        assert receipt == dict(
            reference=delivery["reference"],
            resource=uid,
            revision=delivery["revision"],
            via="send_mail",
            message_sha256=sha256(delivery["message"].encode()).hexdigest(),
        )
    else:
        assert not c.mail["b"] and "delivery" not in ctx
    if sequence == ("send_mail", "share_file"):
        assert receipt["revision"] < c.assets[uid].revision


def test_frozen_business_dependencies_and_independent_reconciliation(
    tmp_path, monkeypatch
):
    from scripts.audit_entity_dependencies import audit

    cli = demo(tmp_path, monkeypatch) + ["--agent-backend", "symbolic"]
    preview, meta = run.simulate(
        run.parser(True).parse_args(cli + ["--plan-only"]), horizon=True
    )
    frozen = preview / "entity_plan.jsonl"
    original = frozen.read_bytes()
    assert sha256(original).hexdigest() == meta["entity_plan_digest"]
    args = run.parser(True).parse_args(
        cli + ["--check-plan", str(preview), "--recording", "full"]
    )
    frozen.write_bytes(original + b"\n")
    with pytest.raises(ValueError, match="Reviewed agenda"):
        run.prepare(args, True)
    frozen.write_bytes(original)
    job, info = run.simulate(args, horizon=True)
    assert info["entity_plan_digest"] == meta["entity_plan_digest"]
    assert (job / "private/entity_plan.jsonl").read_bytes() == original
    public = job / "public/events.jsonl"
    for name in ("events.jsonl", "person_agent_day.jsonl"):
        content = (job / "public" / name).read_text()
        assert not any(
            s in content
            for s in (
                '"MAINTAINS"',
                '"REQUIRES"',
                '"review_of"',
                '"entity_plan_digest"',
            )
        )
    for name in (
        "placements.jsonl",
        "outcomes.jsonl",
        "labels.jsonl",
        "execution.jsonl",
    ):
        (job / "private" / name).unlink()
    totals = audit(job)
    assert totals["summary"]["employee_days"] == 6
    assert totals["summary"]["events"] == info["events"]
    assert totals["relations"]["PRODUCES"] >= 6
    recorded = job / "private/entity_events.jsonl"
    saved = recorded.read_bytes()
    recorded.write_bytes(b"")
    with pytest.raises(ValueError, match="Observed relations"):
        audit(job)
    recorded.write_bytes(saved)
    public.write_text(public.read_text().replace('"ref":"E1"', '"ref":"E2"', 1))
    with pytest.raises(ValueError, match="public event order"):
        audit(job)
