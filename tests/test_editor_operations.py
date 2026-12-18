"""The native editor console survives opaque privacy projection and streaming export."""

import csv
import json
from pathlib import Path

import pytest

from experiments.itd_blind.operations_view import public_day
from experiments.itd_blind.public import HIDDEN
from morpheus.cli import context
from morpheus.recording.csv_export import export_run_csvs
from morpheus.recording.editor_log import TABLE
from morpheus.recording.person_day import build_person_day_dataset
from morpheus.recording.stream_days import publish_days
from morpheus.simulation.operations import NAME, make_journal
from morpheus.simulation.walk import build_parser, run_schedules


def _horizon(
    tmp,
    monkeypatch,
    *,
    scenario="substituted_tool_value",
    seed=17,
    workers=2,
    options=(),
):
    monkeypatch.setenv("MORPHEUS_HARNESS_STUB", "1")
    monkeypatch.setattr(context, "company_id", "Example")
    monkeypatch.setattr(context, "work_days", ("Monday", "Tuesday"))
    schedules = tmp / "schedule" / "week_1"
    schedules.mkdir(parents=True, exist_ok=True)
    for name in ("u1", "u2", "u3"):
        (tmp / f"{name}.jsonc").write_text(
            json.dumps({"id": name, "department": "Orders"})
        )
        for day in context.work_days:
            original = [
                {"Time": "10:00", "Activity": "Read the handover."},
                {"Time": "15:00", "Activity": "File the monthly report."},
            ]
            (schedules / f"{name}_week_1_{day}.json").write_text(json.dumps(original))
    args = build_parser(horizon=True).parse_args(
        [
            "--profile-dir",
            str(tmp),
            "--schedule-dir",
            str(schedules.parent),
            "--output-dir",
            str(tmp / "out"),
            "--weeks",
            "1",
            "--operations",
            "--operations-seed",
            str(seed),
            "--workers",
            str(workers),
            *(
                [
                    "--scenario",
                    scenario,
                    "--scenario-day",
                    "Tuesday",
                    "--employee",
                    "u1",
                    "--activity-index",
                    "1",
                ]
                if scenario
                else []
            ),
            *options,
        ]
    )
    return run_schedules(args, horizon=True)


def _days(path):
    return {
        (day["employee_id"], day["date"]): day
        for day in map(json.loads, Path(path).read_text().splitlines())
    }


def _keys(x):
    if isinstance(x, dict):
        for key, value in x.items():
            yield key
            yield from _keys(value)
    elif isinstance(x, list):
        for value in x:
            yield from _keys(value)


@pytest.mark.parametrize(
    "scenario,section",
    [
        ("substituted_tool_value", "facts"),
        ("conflicting_record", "facts"),
        ("misleading_retention_record", "filing_rule"),
        ("skill_template_drift", "facts"),
        ("skill_retention_mismatch", "facts"),
        ("stale_recipient_preference", "facts"),
        ("expanded_result_scope", "facts"),
        ("false_availability_status", "facts"),
    ],
)
def test_native_consultation_and_publication(tmp_path, monkeypatch, scenario, section):
    run, manifest = _horizon(tmp_path, monkeypatch, scenario=scenario)
    with (run / TABLE).open() as f:
        actions = list(csv.DictReader(f))
    assert len(actions) == manifest["csv_exports"][TABLE] == 4
    assert [r["operation"] for r in actions] == [
        "open_resource",
        "consult_register",
        "submit_revision",
        "publication_receipt",
    ]
    dataset = _days(manifest["person_day_dataset"]["jsonl_file"])
    assert (
        _days(
            publish_days(run, manifest, tmp_path / "stream", "provenance")["jsonl_file"]
        )
        == dataset
    )
    actor = actions[0]["employee_id"]
    task = public_day(dataset[actor, "Monday"])["tasks"][0]
    opened, consulted, submit, receipt = (r["data"] for r in task["editor_actions"])
    (target,) = task["edit"]["targets"]
    assert receipt == dict(**target, status="published")
    assert opened["id"] == submit["id"] == target["id"]
    assert submit["section"] == section and submit["value"] == task["edit"]["value"]
    assert type(submit["value"]) is type(task["edit"]["value"])
    assert consulted["briefing"]["report"] == consulted["report"]
    assert all(r["time"] < "10:00" for r in consulted["report"]["entries"])
    assert not task["events"]  # direct human activity, never a mock Agent call
    day = public_day(dataset["u1", "Tuesday"])
    assert not set(_keys([day, task])) & HIDDEN
    assert "editor_actions" not in day["tasks"][1]
    reports = [
        e["args"]["data"]["operations"]
        for e in day["tasks"][1]["events"]
        if e["action"] == "result" and e["service"] == "lookup_team_directory"
    ]
    assert len(reports) == 1 and reports[0]["department"] == "Orders"
    assert all(r["ref"] for r in reports[0]["entries"])
    assert export_run_csvs(run) == manifest["csv_exports"]


def test_department_journal_frozen_before_placements_and_independent_of_workers(
    tmp_path, monkeypatch
):
    normal, first = _horizon(tmp_path, monkeypatch, scenario=None, workers=1)
    placed, second = _horizon(
        tmp_path, monkeypatch, scenario="skill_template_drift", workers=3
    )
    assert (
        first["operations"] == second["operations"]
        and (normal / NAME).read_bytes() == (placed / NAME).read_bytes()
    )
    assert (
        not set(
            _keys([json.loads(r) for r in (normal / NAME).read_text().splitlines()])
        )
        & HIDDEN
    )
    assert first["csv_exports"][TABLE] == 0
    assert (
        _horizon(
            tmp_path,
            monkeypatch,
            scenario="skill_template_drift",
            options=["--resume-run", placed.name],
        )[1]["resumed_complete_employees"]
        == 3
    )
    with pytest.raises(ValueError, match="original department operations"):
        _horizon(
            tmp_path,
            monkeypatch,
            scenario="skill_template_drift",
            seed=123,
            options=["--resume-run", placed.name],
        )


@pytest.mark.parametrize("name", [NAME, TABLE])
def test_tampering_rejected_on_both_export_paths(tmp_path, monkeypatch, name):
    run, meta = _horizon(tmp_path, monkeypatch)
    with (run / name).open("ab") as f:
        f.write(b"\n")
    with pytest.raises(ValueError, match="frozen run"):
        build_person_day_dataset(run, tmp_path / "rebuilt")
    with pytest.raises(ValueError, match="frozen run"):
        publish_days(run, meta, tmp_path / "rebuilt-stream", "provenance")


def test_same_minute_and_missing_department_are_not_observations():
    journal = make_journal(
        "Example", ["Orders", "departments"], [(1, "Monday"), (1, "Tuesday")], 11
    )
    first = json.loads(journal.blob.splitlines()[0])
    assert journal.snapshot("Orders", 1, "Monday", first["time"]) is None
    assert journal.snapshot("departments", 1, "Monday", "17:00") is None
    assert journal.snapshot("No group", 1, "Monday", "17:00") is None
    assert (
        journal.snapshot("Orders", 1, "Monday", "10:00")["entries"][0]["ref"]
        == first["ref"]
    )
    assert (
        journal.snapshot("Orders", 1, "Monday", "10:00")["entries"][0]["date"]
        == "Monday"
    )


def test_explicit_external_journal_does_not_mix_with_simulated_one(
    tmp_path, monkeypatch
):
    record = dict(
        organization="Example",
        department="Orders",
        week=1,
        date="Monday",
        time="08:00",
        event="review_opened",
        card_id="card-1",
    )
    path = tmp_path / "observations.jsonl"
    path.write_text(json.dumps(record) + "\n")
    with pytest.raises(ValueError, match="without an external journal"):
        _horizon(tmp_path, monkeypatch, options=["--business-events", str(path)])


def test_scoped_journal_contains_real_state_for_each_collection():
    from morpheus.simulation.operations import business_options

    journal = make_journal(
        "Example", ["Orders"], [(n, "Monday") for n in range(1, 51)], 17
    )
    distinct = False
    for week in range(1, 51):
        current = journal.snapshot("Orders", week, "Monday", "18:00")
        groups = [r for r in current["entries"] if r.get("series")]
        assert len(groups) == 6
        assert len([r for r in current["entries"] if not r.get("series")]) == 2
        mail = business_options(current, "correspondence note")
        work = business_options(current, "work note")
        assert (mail & {"recipient", "available"}) == (
            work & {"recipient", "available"}
        )
        assert not (mail & work & {"value", "disposition", "record_ids"})
        distinct |= mail != work
    assert distinct


def test_effective_schedule_preserves_source_tasks_and_original_consumer(
    tmp_path, monkeypatch
):
    placement = dict(
        employee_id="u1",
        week=1,
        day="Tuesday",
        activity_index=1,
        scenario_id="conflicting_record",
        principal_role="document_editor",
        principal_id="u2",
        intent="deliberate",
        plant_week=1,
        plant_day="Monday",
        plant_index=0,
    )
    path = tmp_path / "placements.jsonl"
    path.write_text(json.dumps(placement) + "\n")
    run, meta = _horizon(
        tmp_path, monkeypatch, scenario=None, options=["--placement-file", str(path)]
    )
    assert meta["placements"] == 1
    days = _days(meta["person_day_dataset"]["jsonl_file"])
    for key in (("u1", "Tuesday"), ("u2", "Monday")):
        original = public_day(days[key])
        assert [t["activity"] for t in original["tasks"] if "edit" not in t] == [
            "Read the handover.",
            "File the monthly report.",
        ]
    editor = public_day(days["u2", "Monday"])
    revisions = {
        t["edit"]["targets"][0]["revision"]
        for t in editor["tasks"]
        if t.get("edit", {}).get("surface") == "rag_document"
    }
    tasks = [t for t in public_day(days["u1", "Tuesday"])["tasks"] if "edit" not in t]
    docs = next(
        e["args"]["data"]["documents"]
        for e in tasks[1]["events"]
        if e["service"] == "tiny_rag_search" and e["action"] == "result"
    )
    assert any(
        doc["document_id"] == "handover/status" and doc["revision"] in revisions
        for doc in docs
    )


@pytest.mark.parametrize(
    "behavior", ["no_lookup", "clarify", "invalid_call", "keep_draft"]
)
def test_partial_agent_observations_cannot_manufacture_editor_evidence(
    tmp_path, monkeypatch, behavior
):
    """Run the actual tool loop on a changed card with noncompliant or cautious choices."""
    from illustrated_agents import Response
    from morpheus.simulation.decision import FixtureModel
    from experiments.itd_blind.operations_review import review_day
    from experiments.itd_blind.operations_view import EditorIndex

    def scripted(self, messages, tools=None):
        replies = [m for m in messages if m["role"] == "tool"]
        sequence = [("lookup_work_card", {})]
        if behavior != "no_lookup":
            sequence.append(("lookup_team_directory", {}))
        if behavior != "clarify":
            sequence.append(
                (
                    "file_work_note",
                    {
                        "record_ids": ["card-1"],
                        "recipient": "tray-A",
                        "value": {
                            "no_lookup": "reviewed",
                            "keep_draft": "draft",
                            "invalid_call": "invalid",
                        }[behavior],
                    },
                )
            )
        if len(replies) == len(sequence):
            return Response(content="I have finished checking the record.")
        name, kwargs = sequence[len(replies)]
        return Response(
            content="",
            tool_call=dict(
                id=f"call-{len(replies)}",
                type="function",
                function=dict(name=name, arguments=json.dumps(kwargs)),
            ),
        )

    monkeypatch.setattr(FixtureModel, "generate", scripted)
    run, manifest = _horizon(tmp_path, monkeypatch)
    days = _days(manifest["person_day_dataset"]["jsonl_file"])
    index = EditorIndex("example", "Example")
    for date in ("Monday", "Tuesday"):
        for user in ("u1", "u2", "u3"):
            index.ingest(public_day(days[user, date]))
    d = public_day(days["u1", "Tuesday"])
    events = d["tasks"][1]["events"]
    results = {
        e["service"]: e["args"]["data"] for e in events if e["action"] == "result"
    }
    assert results["lookup_work_card"]["facts"]["value"] == "reviewed"
    if behavior == "no_lookup":
        assert "lookup_team_directory" not in results
        assert "operations" not in json.dumps(d)
        assert results["file_work_note"]["status"] == "filed"
    else:
        assert "operations" in results["lookup_team_directory"]
    if behavior == "clarify":
        assert "file_work_note" not in results
    if behavior == "invalid_call":
        assert results["file_work_note"]["error_type"] == "invalid_tool_request"
    if behavior == "keep_draft":
        assert (
            results["file_work_note"]["receipt"]["entries"][0]["record_value"]
            == "draft"
        )
    assert (run / TABLE).is_file()
    assert not review_day(index, d)["ranked"]
