"""Calendar overlap is a property of planned primary workspaces only."""

from hashlib import sha256
import json

import pytest

from scripts.audit_project_calendar import audit


@pytest.fixture
def calendar(tmp_path):
    # One day for each person. A has both a project group collision and
    # control work. B works on two controls and C has department work only.
    portfolios = {
        "a": ["X001", "X002", "X006"],
        "b": ["X006", "X007"],
        "c": ["X001"],
    }
    teams = {
        f"X{i:03}": dict(members=[u for u, p in portfolios.items() if f"X{i:03}" in p])
        for i in (1, 2, 6, 7)
    }
    portfolio = dict(
        projects=teams, employees={u: dict(projects=p) for u, p in portfolios.items()}
    )
    agenda = []
    for user, activities in {
        "a": ["X001", "X002", "X006", "X001"],
        "b": ["P002", "X006", "X007"],
        "c": ["P003", "P003"],
    }.items():
        for index, project in enumerate(activities):
            agenda.append(
                dict(
                    user=user,
                    week=1,
                    day="Monday",
                    time=f"{10 + index}:00",
                    index=index,
                    project=project,
                )
            )
    agenda.sort(key=lambda r: (r["time"], r["user"]))

    def save():
        data = "".join(json.dumps(r) + "\n" for r in agenda).encode()
        roster = json.dumps(portfolio).encode()
        manifest = dict(
            status="planned",
            industry="finance",
            schedule_mode="matrix",
            schedule_version="matrix-v2",
            employees=3,
            roster_size=3,
            person_days=3,
            activities=9,
            calendar_digest=sha256(data).hexdigest(),
            portfolio_digest=sha256(roster).hexdigest(),
        )
        (tmp_path / "manifest.json").write_text(json.dumps(manifest))
        (tmp_path / "agenda.jsonl").write_bytes(data)
        (tmp_path / "portfolio.json").write_bytes(roster)
        return tmp_path

    return portfolio, agenda, save


def test_project_counts_use_distinct_days_and_separate_roster_from_work(calendar):
    _, _, save = calendar
    plan = save()
    before = {p.name: p.read_bytes() for p in plan.iterdir()}
    report = audit(plan)
    assert before == {p.name: p.read_bytes() for p in plan.iterdir()}
    assert report["mode"] == "planned_project_overlap"
    assert report["summary"] == dict(
        employees=3,
        employee_days=3,
        activities=9,
        shared_project_activities=6,
        department_activities=3,
        department_only_days=1,
        shared_project_days=2,
        department_and_project_days=1,
        multi_project_days=2,
        control_only_project_days=1,
        mixed_control_experiment_days=1,
        multi_experiment_group_days=1,
        overlap_days=1,
    )
    assert report["projects"]["X001"] == dict(
        group="prompt", employees=1, employee_days=1, activities=2, roster_employees=2
    )
    assert report["groups"]["control"] == dict(
        employees=2, employee_days=2, activities=3, roster_employees=2
    )
    assert report["groups"]["skill"]["activities"] == 0
    assert len(report["project_pairs"]) == 6
    assert sum(p["employee_days"] for p in report["project_pairs"]) == 4


def test_alternate_grouping_leaves_activity_counts_unchanged(calendar):
    _, _, save = calendar
    plan = save()
    groups = {p: "control" for p in audit(plan)["mapping"]}
    alternate = audit(plan, groups)
    assert alternate["groups"]["control"]["activities"] == 6
    assert alternate["summary"]["overlap_days"] == 0
    assert alternate["summary"]["multi_project_days"] == 2
    groups["X006"] = "directory"
    with pytest.raises(ValueError, match="recognized group"):
        audit(plan, groups)
    groups.pop("X006")
    with pytest.raises(ValueError, match="recognized group"):
        audit(plan, groups)


@pytest.mark.parametrize("name", ("portfolio.json", "agenda.jsonl"))
def test_rejects_changed_frozen_input(calendar, name):
    _, _, save = calendar
    plan = save()
    path = plan / name
    path.write_bytes(b" " + path.read_bytes())
    with pytest.raises(ValueError, match="digest mismatch"):
        audit(plan)


@pytest.mark.parametrize(
    "fault", ("membership", "project", "outside", "missing", "duplicate", "conflict")
)
def test_invalid_plans_with_matching_digests_are_rejected(calendar, fault):
    portfolio, agenda, save = calendar
    if fault == "membership":
        portfolio["projects"]["X001"]["members"].remove("a")
    elif fault == "project":
        agenda[0]["project"] = "X999"
    elif fault == "outside":
        agenda[0]["project"] = "X007"
    elif fault == "missing":
        agenda.pop()
    elif fault == "duplicate":
        agenda[-1]["index"] = 1
    elif fault == "conflict":
        agenda[-1]["time"] = "12:00"
    with pytest.raises(ValueError):
        audit(save())
