"""Exercise the fresh planning entry point with recorded, local model responses."""

import json
from types import SimpleNamespace

import pytest

from morpheus.cli import context
from morpheus.enterprise import run
from morpheus.planning import daily_schedules as daily
from morpheus.planning import matrix, weekly_goals
from morpheus.planning.workplace import VERSION, planning_context
from scripts import generate_experiment_schedules as generator


def write(path, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(data))


def test_generator_preserves_older_and_complete_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(generator, "OUTPUT_ROOT", tmp_path)
    old = tmp_path / "ai/scenario_manifest.json"
    write(old, dict(scenario="ai", schedule_version=VERSION))
    snapshot = old.read_bytes()
    with pytest.raises(ValueError, match="Preserving"):
        generator.write_manifest("ai")
    assert old.read_bytes() == snapshot
    generator.write_manifest("internet")
    root = tmp_path / "internet"
    manifest = json.loads((root / "scenario_manifest.json").read_text())
    assert manifest["schedule_version"] == matrix.VERSION
    assert weekly_goals._requires_assignment(root / "meeting_logs")
    assert generator.scenario_env("internet")["MORPHEUS_DAILY_SCHEDULE_MAX"] == "6"
    generator.publish_coverage(root, complete=False)
    generator.write_manifest("internet")
    generator.publish_coverage(root, complete=True)
    with pytest.raises(ValueError, match="Preserving"):
        generator.write_manifest("internet")


def test_native_planning_binds_workspace_and_current_stage(tmp_path, monkeypatch):
    monkeypatch.setattr(generator, "OUTPUT_ROOT", tmp_path)
    generator.write_manifest("internet")
    root = tmp_path / "internet"
    profiles = root / "generated_members"
    meetings = root / "meeting_logs"
    calendar = root / "init_schedule"
    monkeypatch.setattr(context, "profile_output_dir", str(profiles))
    monkeypatch.setattr(context, "company_config_path", str(root / "empty-team.json"))
    monkeypatch.setattr(context, "meeting_log_dir", str(meetings))
    monkeypatch.setattr(context, "work_days", ("Monday", "Tuesday"))
    monkeypatch.setattr(daily, "days", context.work_days)
    monkeypatch.setattr(context, "daily_schedule_max_entries", 4)
    monkeypatch.setattr(context, "max_attempt", 5)
    roles = {"a": "Engineer", "b": "Tester"}
    roster = [
        dict(
            id="a",
            department="engineering",
            role=roles["a"],
            application={"password": "sentinel"},
        ),
        dict(id="b", department="quality assurance", role=roles["b"]),
    ]
    goals = []
    for p in roster:
        write(profiles / f"{p['id']}.jsonc", p)
        goals.append(
            dict(
                id=p["id"],
                week=3,
                department=p["department"],
                department_head=p["id"],
                planning_protocol="department_head_council_then_department_meetings",
                detailed_goals=["Compare pilot coverage and identify evidence gaps."],
            )
        )
    write(meetings / "meeting_schedule_week_3.json", goals)
    company = planning_context(roster)
    project = company.portfolio["projects"]["X001"]
    attempts = []

    def propose(system, text):
        data = json.loads(text)
        assert "sentinel" not in text
        user = data["employee_id"]
        attempts.append(user)
        workplace = data["workplace"]
        assert "2 to 6" in system and "conditional on delivery" in system
        assert "tool sequences" in system and "prefilled answers" in system
        brief = workplace["shared_projects"]["X001"]
        assert "stages" not in brief
        assert brief["current_stage"] == project["stages"][1]
        assert set(data["contacts"]) == {"a", "b"} - {user}
        assert workplace["project_profile"]["assignments"]["X001"]["responsibility"]
        local = next(
            m["id"]
            for m in workplace["materials"]
            if m["project"] == workplace["project"]
        )
        shared = next(
            m["id"]
            for m in workplace["materials"]
            if m["project"] == "X001" and m["kind"] == "report"
        )
        rows = [
            dict(
                Time="10:30",
                Activity="Assess pilot coverage and list missing tests.",
                Resources=[shared],
            ),
            dict(
                Time="12:00",
                Activity="Compare local records with the department scope.",
                Resources=[local],
            ),
        ]
        if user == "a":
            rows[0]["Contact"] = "b"
        tuesday = [
            dict(
                Time=f"{i + 10}:00",
                Activity=f"Compare the figures for coverage area {i}.",
                Resources=[shared],
            )
            for i in range(6)
        ]
        if len(attempts) == 1:
            rows[0]["Resources"].append(local)
        elif len(attempts) == 2:
            rows.pop()
        elif len(attempts) == 3:
            tuesday.append(
                dict(Time="17:00", Activity="Extra review.", Resources=[shared])
            )
        return json.dumps(dict(Monday=rows, Tuesday=tuesday))

    monkeypatch.setattr(daily, "run_text_prompt", propose)
    for user in roles:
        daily.export_weekly_schedule_to_daily(
            str(calendar), 3, user, dict(roles, other="Unknown"), roster, company
        )
    assert attempts == ["a", "a", "a", "a", "b"]
    args = run.parser(True).parse_args(
        [
            "--profile-dir",
            str(profiles),
            "--schedule-dir",
            str(calendar),
            "--start-week",
            "3",
            "--weeks",
            "1",
            "--output-dir",
            str(tmp_path / "plans"),
            "--plan-only",
        ]
    )
    directory, plan = run.simulate(args, horizon=True)
    assert plan["schedule_version"] == matrix.VERSION
    assert plan["planning"]["model_objectives"] == plan["activities"] == 16
    assert plan["planning"]["cross_department_handoffs"] == 1
    assert plan["portfolio_digest"] and (directory / "portfolio.json").is_file()
    assert generator.verify("internet")["invalid_daily_schedule_files"] == 0
    key = (calendar, 3, "a", company, goals[0])
    assert daily._employee_week_ready(*key)
    project["stages"][1] = "Changed focus for this stage"
    assert not daily._employee_week_ready(*key)
    monday = calendar / "week_3/a_week_3_Monday.json"
    rows = json.loads(monday.read_text())
    write(monday, rows[:1])
    assert generator.verify("internet")["invalid_daily_schedule_files"] == 1


def test_coverage_requires_the_reviewed_portfolio(tmp_path, monkeypatch):
    monkeypatch.setattr(generator, "OUTPUT_ROOT", tmp_path)
    root = tmp_path / "finance"
    plan = dict(
        status="planned",
        schedule_version=matrix.VERSION,
        person_days=5000,
        activities=15800,
        planning=dict(model_objectives=15800),
        output=str(root / "calendars/run"),
        calendar_digest="calendar",
        resource_digest="resources",
        entity_plan_digest="entities",
    )
    monkeypatch.setattr(generator, "verify", lambda name: dict(drafts_complete=True))
    monkeypatch.setattr(
        generator.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout=json.dumps(plan)),
    )
    with pytest.raises(ValueError, match="Incomplete matrix"):
        generator.run_scenario("finance")
    path = root / "schedule_coverage.json"
    assert not json.loads(path.read_text())["complete"]
    plan["portfolio_digest"] = "portfolio"
    assert generator.run_scenario("finance") == 0
    result = json.loads(path.read_text())
    assert result["complete"] and result["portfolio_digest"] == "portfolio"
