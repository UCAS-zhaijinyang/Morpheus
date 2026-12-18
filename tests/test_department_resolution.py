"""Membership comes from organizational data, independent of scenario and edit labels."""

import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from morpheus.simulation import walk
from morpheus.simulation.departments import (
    organization_departments,
    resolve_department,
    same_department,
)


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


@pytest.mark.parametrize(
    "missing", [None, "", "   ", " Departments ", "unknown", "N/A", 0, []]
)
def test_absence_is_not_a_peer_group(missing):
    assert not same_department(missing, missing)
    assert not same_department(missing, "Operations")
    assert resolve_department({"role": "OpaqueLead", "department": missing}, []) is None


def test_day_membership_requires_consistent_positive_evidence():
    assert same_department("Quality   Assurance", "  quality assurance ")
    assert not same_department("Operations", "Finance")
    assert resolve_department({}, [{"department": "Operations"}, {}]) == "Operations"
    assert (
        resolve_department({"department": "Finance"}, [{"department": "Operations"}])
        is None
    )
    assert (
        resolve_department(
            {}, [{"department": "Finance"}, {"department": "Operations"}]
        )
        is None
    )
    assert (
        resolve_department({}, [{"department": "Departments"}], ["Finance"])
        == "Finance"
    )
    assert resolve_department({}, [{"department": "Finance"}], ["Operations"]) is None


def test_roster_and_role_allocations_remain_independent_claims(tmp_path):
    _write(tmp_path / "scenario_manifest.json", {"company_id": "company"})
    _write(
        tmp_path / "team/company.json",
        {
            "Quality": {"roles": [{"abbr": "qa", "count": 2}]},
            "Service": {"roles": [{"abbr": "qa", "count": 1}]},
        },
    )
    _write(
        tmp_path / "meeting_logs/hierarchy.json",
        {
            "departments": [
                {"department": "Operations", "members": [{"id": "ops-a"}]},
                {"department": "Finance", "members": [{"id": "qa-2"}]},
                {"department": "departments", "members": [{"id": "opaque"}]},
            ]
        },
    )
    ids = {"qa-1", "qa-2", "qa-3", "qa-X", "qa-01", "ops-a", "opaque"}
    groups = organization_departments(tmp_path, "company", ids)
    assert set(groups) == {"qa-1", "qa-2", "ops-a"}
    assert resolve_department({}, [], groups["ops-a"]) == "Operations"
    assert resolve_department({}, [], groups["qa-1"]) is None
    assert resolve_department({}, [], groups["qa-2"]) is None
    assert not organization_departments(tmp_path, "other", ids)


@pytest.mark.parametrize("use_team", [False, True])
def test_missing_profile_department_uses_schedule_or_named_team_without_mutating_inputs(
    tmp_path,
    monkeypatch,
    use_team,
):
    monkeypatch.setattr(walk.config, "company_id", "business")
    monkeypatch.setattr(walk.config, "work_days", ("Monday", "Tuesday"))
    monkeypatch.setenv("MORPHEUS_FILE_ROOT", str(tmp_path / "files"))
    _write(tmp_path / "scenario_manifest.json", {"company_id": "business"})
    users = {"act-1": "Accounting", "ops-1": "Operations", "ops-2": "Operations"}
    if use_team:
        _write(
            tmp_path / "team/business.json",
            {
                "departments": [
                    {"name": "Operations", "roles": [{"abbr": "ops", "count": 2}]},
                    {"name": "Accounting", "roles": [{"abbr": "act", "count": 1}]},
                ]
            },
        )
        _write(
            tmp_path / "meeting_logs/hierarchy.json",
            {
                "departments": [
                    {
                        "department": "departments",
                        "members": [{"id": user} for user in users],
                    },
                ]
            },
        )
    schedules = tmp_path / "init_schedule"
    profiles = tmp_path / "generated_members"
    for user, department in users.items():
        _write(profiles / f"{user}.jsonc", {"id": user, "role": "OpaqueRole"})
        for day in walk.config.work_days:
            row = {
                "Time": "10:00",
                "Activity": "Prepare the handover",
                "department": department,
            }
            if use_team:
                row.update(department="departments", department_head="placeholder-head")
            _write(schedules / "week_1" / f"{user}_week_1_{day}.json", [row])
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    # With this seed the unfiltered fallback would have selected act-1.
    args = walk.build_parser(horizon=True).parse_args(
        [
            "--profile-dir",
            str(profiles),
            "--schedule-dir",
            str(schedules),
            "--output-dir",
            str(tmp_path / "runs"),
            "--weeks",
            "1",
            "--workers",
            "1",
            "--business-changes",
            "--change-seed",
            "217",
            "--agent-backend",
            "symbolic",
        ]
    )
    run, summary = walk.run_schedules(args, horizon=True)
    assert summary["routine_edits"] == 1
    (write,) = map(json.loads, (run / "surface_writes.jsonl").read_text().splitlines())
    assert write["author_id"] == "ops-2"
    records = [
        json.loads(s)
        for s in (run / "ops-2/week_1/Monday.jsonl").read_text().splitlines()
    ]
    assert len(records) == 2
    for item in records:
        assert item["context"]["department"] == "Operations"
        assert "department_head" not in item["context"]
    (directory,) = [
        e["data"]
        for e in records[0]["events"]
        if e["event_type"] == "agent_tool_result"
        and e["tool_name"] == "lookup_team_directory"
    ]
    assert directory["scope"]["department"] == "Operations"
    assert all(p.read_bytes() == contents for p, contents in before.items())
