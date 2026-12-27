"""Offline checks for partial department extraction and exact-input resumption."""

import json
import shutil

import pytest

from morpheus.planning import weekly_goals as weekly


@pytest.fixture
def workplace(tmp_path, monkeypatch):
    root = tmp_path / "first"
    directory = root / "meeting_logs"
    directory.mkdir(parents=True)
    (root / "scenario_manifest.json").write_text('{"schedule_version":"matrix-v2"}')
    members = {"a": "Research", "b": "Finance"}
    data = dict(
        planning_protocol="department_head_council_then_department_meetings",
        planning_digest="current-plan",
        head_council="Coordinate a review",
        department_meetings={"Research": "a draft", "Finance": "b review"},
        hierarchy=dict(
            departments=[
                dict(department=dept, leader_id=m, members=[dict(id=m)])
                for m, dept in members.items()
            ]
        ),
    )
    (directory / "hierarchical_meeting_minutes.json").write_text(json.dumps(data))
    monkeypatch.setenv("DEEPSEEK_MODEL", "deepseek-v4.1-flash")
    monkeypatch.setattr(weekly.config, "max_attempt", 2)
    return directory, members


def test_only_completed_departments_survive_failure(workplace, monkeypatch):
    directory, roles = workplace
    calls = []

    def extract(prompt, minutes):
        calls.append(minutes)
        if len(calls) == 2:
            raise RuntimeError("interrupted")
        return json.dumps([dict(id=minutes[0], week=1, detailed_goals=[minutes])])

    monkeypatch.setattr(weekly, "run_text_prompt", extract)
    path = directory / "meeting_schedule_week_1.json"
    with pytest.raises(RuntimeError, match="interrupted"):
        weekly.summarize_weekly_schedule(directory, list(roles), roles, 1)
    assert not path.exists()
    weekly.summarize_weekly_schedule(directory, list(roles), roles, 1)
    assert calls == ["a draft", "b review", "b review"]
    assert weekly._week_ready(path, list(roles), roles)
    assert [row["id"] for row in json.loads(path.read_text())] == list(roles)
    for cache in (directory / "weekly_checkpoints").rglob("*.json"):
        if json.loads(cache.read_text())[0]["id"] == "a":
            cache.write_text('[{"id":"a","week":1,"detailed_goals":[]}]')
    assert not weekly._week_ready(path, list(roles), roles)
    weekly.summarize_weekly_schedule(directory, list(roles), roles, 1)
    assert calls[3:] == ["a draft"]


def test_changed_inputs_and_copied_runs_do_not_reuse_stale_goals(
    workplace, monkeypatch
):
    directory, roles = workplace
    calls = []

    def extract(prompt, minutes):
        calls.append(minutes)
        return json.dumps(
            [
                dict(
                    id=minutes[0],
                    week=2 if "week 2" in prompt else 1,
                    detailed_goals=[minutes],
                )
            ]
        )

    monkeypatch.setattr(weekly, "run_text_prompt", extract)

    def refresh(expected, folder=directory, week=1):
        path = folder / f"meeting_schedule_week_{week}.json"
        assert weekly._week_ready(path, list(roles), roles) == (not expected)
        calls.clear()
        weekly.summarize_weekly_schedule(folder, list(roles), roles, week)
        assert calls == expected
        assert weekly._week_ready(path, list(roles), roles)

    refresh(["a draft", "b review"])
    refresh([])
    roles["b"] = "Reviewer"
    refresh(["b review"])
    path = directory / "hierarchical_meeting_minutes.json"
    data = json.loads(path.read_text())
    data["department_meetings"]["Research"] = "a revised"
    path.write_text(json.dumps(data))
    refresh(["a revised"])
    both = ["a revised", "b review"]
    refresh(both, week=2)
    monkeypatch.setenv("DEEPSEEK_MODEL", "gpt-6-luna")
    refresh(both)
    fresh = shutil.copytree(directory.parent, directory.parent.parent / "fresh")
    refresh(both, fresh / "meeting_logs")


@pytest.mark.parametrize(
    "first,feedback", [("[]", "Missing assignments"), ("broken", "valid JSON array")]
)
def test_retry_identifies_error_without_echoing_model_text(
    first, feedback, monkeypatch
):
    prompts = []

    def extract(prompt, minutes):
        prompts.append(prompt)
        assert minutes == "original"
        return (
            first
            if len(prompts) == 1
            else '[{"id":"a","week":1,"detailed_goals":["Draft"]}]'
        )

    monkeypatch.setattr(weekly, "run_text_prompt", extract)
    assert weekly._week_goals("original", {"a": "Writer"}, 1, required=True) == {
        "a": ["Draft"]
    }
    assert len(prompts) == 2 and feedback in prompts[1] and feedback not in prompts[0]
