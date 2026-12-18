"""Post-decision checks are deliberately stricter than an employee-day hit."""

from copy import deepcopy
import json

import pytest

from . import operations_blind as blind, public, publish_native
from .operations_report import (
    aggregate,
    billing,
    evidence_matches,
    rates,
    schedule_match,
)
from .operations_review import review_day
from .operations_view import EditorIndex
from .test_operations_review import reader, writer


def test_only_edits_may_be_interleaved_in_the_original_plan():
    tasks = [
        {"time": "10:00", "activity": "First"},
        {"time": "11:00", "activity": "Second"},
    ]
    expected = [dict(Time=t["time"], Activity=t["activity"]) for t in tasks]
    assert schedule_match(dict(tasks=[tasks[0], {"edit": {}}, tasks[1]]), expected) == 2
    for wrong in (
        tasks[::-1],
        tasks[:1],
        [tasks[0], dict(tasks[1], time="10:59")],
        [tasks[0], dict(tasks[1], activity="Different")],
    ):
        with pytest.raises(ValueError, match="schedule"):
            schedule_match(dict(tasks=wrong), expected)


def test_detached_same_value_audit_respects_typed_value_revision_and_time():
    index = EditorIndex("sample", "example")
    for person, revision, time in (
        ("a", 2, "10:00"),
        ("b", 3, "10:30"),
        ("c", 4, "10:59"),
        ("d", 5, "11:00"),
        ("e", 6, "11:01"),
    ):
        w = writer(person, revision, time)
        w["day"] = 1
        if person == "c":
            w["tasks"][0]["editor_actions"][2]["data"]["section"] = "filing_rule"
        index.ingest(w)
    day = reader()
    decision = review_day(index, day)
    issue = decision["issues"][0]
    actual, matches, multiple, newer = blind.alternatives(
        index, day, issue, issue["evidence"][0]
    )
    assert actual["editor"] == "a" and multiple
    assert [w["editor"] for w in matches] == ["a", "b"]
    assert [w["editor"] for w in newer] == ["b"]
    assert decision["ranked"] == ["a"]


def test_post_score_requires_correct_trigger_and_exact_issued_version():
    index = EditorIndex("sample", "example")
    index.ingest(writer())
    decision = review_day(index, reader())
    trigger = dict(actor_id="writer", write_id="w", surface="tool")
    writes = {
        "w": dict(
            author_id="writer",
            field="value",
            targets=json.dumps([dict(id="work-card-service/card-1", revision=2)]),
        )
    }
    assert evidence_matches(decision, 1, trigger, writes)
    assert not evidence_matches(decision, 2, trigger, writes)
    assert not evidence_matches(decision, 1, dict(trigger, actor_id="other"), writes)
    for rev in (3, True, "2"):
        bad = deepcopy(writes)
        bad["w"]["targets"] = json.dumps(
            [dict(id="work-card-service/card-1", revision=rev)]
        )
        assert not evidence_matches(decision, 1, trigger, bad)


def test_aggregate_recomputes_rates_even_with_empty_surface_denominators():
    successes = rates(dict(tp=3, alerts=4, positive=5, joint_hits=2, eligible=4))
    empty = rates(dict(tp=0, alerts=2, positive=0, joint_hits=0, eligible=0))
    result = aggregate([successes, empty])
    assert result["recall"] == 0.6 and result["precision"] == 0.5
    assert result["f1"] == 6 / 11 and result["joint_top1"] == 0.5


def test_refuse_unmetered_calls_in_claimed_costs(tmp_path):
    folder = tmp_path / "development/monitor-v2/model/internet"
    folder.mkdir(parents=True)
    (folder / "requests.jsonl").write_text('{"estimated":true,"budget_charge":750}\n')
    with pytest.raises(ValueError, match="unmetered"):
        billing(tmp_path)


def test_native_export_refuses_mixed_editor_streams_before_writing(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(public, "ROOT", tmp_path)
    for org in public.ORGS:
        path = tmp_path / "experiment_schedules" / org
        path.mkdir(parents=True)
        public.write(path / "scenario_manifest.json", dict(company_id=org))
    monkeypatch.setattr(
        publish_native,
        "inspect_run",
        lambda org: dict(
            organization_id=org,
            run_id=org,
            agent_model="mock",
            agent_provider="local",
            agent_reasoning_effort="low",
            operations={"seed": 1} if org == "finance" else None,
        ),
    )
    with pytest.raises(ValueError, match="cannot mix"):
        publish_native.publish({org: org for org in public.ORGS})
    assert not (tmp_path / "output").exists()


def test_detached_release_rejects_links_and_changed_bytes(tmp_path):
    original = tmp_path / "original"
    original.write_text("data")
    detached = tmp_path / "internet.jsonl"
    detached.symlink_to(original)
    meta = dict(
        org="internet",
        observations=public.file_hash(original),
        backend="tinyagent_stub",
        days=5000,
        employees=100,
    )
    manifest = dict(
        schema="department-operations-v3",
        fixture=True,
        scenes=dict(internet=meta, finance={}, ai={}),
    )
    public.write(tmp_path / "release.json", manifest)
    with pytest.raises(ValueError, match="integrity"):
        blind.load(tmp_path, "internet")
    detached.unlink()
    detached.write_text("different")
    with pytest.raises(ValueError, match="integrity"):
        blind.load(tmp_path, "internet")
    detached.write_text("data")
    assert blind.load(tmp_path, "internet")[0] == detached
    manifest["fixture"] = False
    public.write(tmp_path / "release.json", manifest)
    with pytest.raises(ValueError, match="backend"):
        blind.load(tmp_path, "internet")


def test_public_case_exhibit_cannot_embed_active_log_text_or_credentials():
    from .operations_exhibit import render, START, END

    template = "<!doctype html>" + START + "{}" + END
    inert = {"log": "</script><script>alert(1)</script>", "employee": "A&B"}
    data = render(template, inert)
    assert data.count("<script") == 1 and data.count("</script>") == 1
    assert json.loads(data.split(START)[1].split(END)[0]) == inert
    with pytest.raises(ValueError, match="credential"):
        render(template, {"example": "sk-" + "x" * 26})


def test_scoped_history_does_not_break_timestamp_ties_by_file_order():
    from .operations_report import _latest, _scope

    actual = dict(editor="a", day=2, time="10:40")
    same = dict(actual, editor="b")
    earlier = dict(actual, editor="b", time="10:00")
    later = dict(actual, editor="c", time="10:59")
    assert _latest([actual, earlier], "a") == "same"
    assert _latest([same, actual], "a") == _latest([actual, same], "a") == "tied"
    assert _latest([actual, same, later], "a") == "different"
    index = EditorIndex("sample", "example")
    index.ingest(writer())
    first = index.history("work-card-service/card-1", 1, "11:00")[0]
    other = deepcopy(first)
    other["actions"][2]["data"]["workflow"] = "correspondence note"
    assert _scope(first) != _scope(other)
    other = deepcopy(first)
    other["actions"][1]["data"]["report"]["department"] = "New team"
    assert _scope(first) != _scope(other)


def test_replication_seeds_and_criteria_are_separate_from_verification():
    from .operations_repeat import _seed
    from .operations_generate import PROTOCOL

    assert _seed("operations") == 42101502
    assert _seed("routine") == 99796253
    assert PROTOCOL["verification"]["operations_seed"] != _seed("operations")
    assert PROTOCOL["verification"]["change_seed"] != _seed("routine")
