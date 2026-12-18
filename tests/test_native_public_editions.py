"""Native edition and public-view integration tests. No network or truth-table input."""

import csv
import hashlib
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from experiments.itd_blind.public import HIDDEN, project  # noqa: E402
import morpheus.cli.context as config  # noqa: E402
from morpheus.recording.person_day import build_person_day_dataset  # noqa: E402
from morpheus.recording.stream_days import publish_days  # noqa: E402
from morpheus.simulation.walk import build_parser, run_schedules  # noqa: E402


def _run(root, monkeypatch, scenario, *options):
    source = root / "schedules" / "week_1"
    source.mkdir(parents=True)
    monkeypatch.setenv("MORPHEUS_HARNESS_STUB", "1")
    monkeypatch.setattr(config, "work_days", ("Monday", "Tuesday"))
    for user in ("editor", "analyst"):
        (root / f"{user}.jsonc").write_text(json.dumps({"id": user}))
        for day in config.work_days:
            rows = [
                {"Time": "10:00", "Activity": "Review the quarterly handover"},
                {"Time": "15:00", "Activity": "Prepare the quarterly handover note"},
            ]
            (source / f"{user}_week_1_{day}.json").write_text(json.dumps(rows))
    args = build_parser(horizon=True).parse_args([
        "--profile-dir", str(root), "--schedule-dir", str(source.parent), "--output-dir", str(root / "out"),
        "--weeks", "1", "--employee", "analyst", "--scenario-day", "Tuesday", "--activity-index", "1",
        "--agent-backend", "tinyagent", "--scenario", scenario, *options,
    ])
    return run_schedules(args, horizon=True)


def _days(file):
    days = [json.loads(line) for line in file.read_text().splitlines()]
    return {(day["employee_id"], day["date"]): day for day in days}


def _keys(value):
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from _keys(item)
    elif isinstance(value, list):
        for item in value:
            yield from _keys(item)


@pytest.mark.parametrize("scenario,component,service", [
    ("substituted_tool_value", "tool_result", "lookup_work_card"),
    ("false_availability_status", "tool_result", "lookup_work_card"),
    ("conflicting_record", "rag_document", "tiny_rag_search"),
    ("skill_template_drift", "skill_record", "load_workflow_skill"),
    ("stale_recipient_preference", "agent_memory", "recall_agent_memory"),
])
def test_writer_read_receipt_survive_native_detector_projection(
    tmp_path, monkeypatch, scenario, component, service,
):
    run, summary = _run(tmp_path, monkeypatch, scenario)
    assert summary["agent_backend"] == "tinyagent_stub"
    info = summary["person_day_dataset"]
    assert info["generation_protocol"] == "activity-actions-v3"
    assert info["revision_model"] == "scheduled-v2"
    path = Path(info["jsonl_file"])
    assert info["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    days = _days(path)
    streamed = publish_days(run, summary, tmp_path / "streamed", "provenance")
    assert _days(Path(streamed["jsonl_file"])) == days
    projected = {key: project(day) for key, day in days.items()}
    assert not set(_keys(list(projected.values()))) & HIDDEN
    writer = "analyst" if component == "agent_memory" else "editor"
    edit = projected[writer, "Monday"]["tasks"][0]["edit"]
    assert set(edit) == {"surface", "field", "value", "targets"}
    assert edit["surface"] == component
    target, = edit["targets"]
    read_task = projected["analyst", "Tuesday"]["tasks"][1]
    assert "edit" not in read_task
    calls = {e["ref"]: e for e in read_task["events"] if e["action"] == "call"}
    results = [e for e in read_task["events"] if e["action"] == "result"]
    assert len(calls) == len(results) and all(calls[e["call"]]["service"] == e["service"] for e in results)
    result, = [e["args"]["data"] for e in results if e["service"] == service]
    resources = result.get("documents", result.get("records", [result]))
    read, = [r for r in resources if r.get("source_id", r.get("document_id")) == target["id"]]
    assert read["revision"] == target["revision"]
    assert type(read["facts"][edit["field"]]) is type(edit["value"])
    assert read["facts"][edit["field"]] == edit["value"]
    receipt = results[-1]["args"]["data"]
    if scenario == "false_availability_status":
        assert receipt["status"] == "deferred" and receipt["reason"] == "card_unavailable"
    else:
        assert receipt["status"] == "filed"
        assert receipt["recipient"] == calls[results[-1]["call"]]["args"]["arguments"]["recipient"]
    if component == "agent_memory":
        assert "editor" not in json.dumps(read_task)
    else:
        assert writer not in json.dumps(read_task)
    raw = json.loads((run / writer / "week_1/Monday.jsonl").read_text().splitlines()[0])
    assert raw["events"][1]["trace_tag"]["schedule_id"] == f"{writer}/week_1/Monday"
    write_tag = raw["events"][1]["entity_tags"][1]
    tool_events = days["analyst", "Tuesday"]["activities"][1]["observations"]["events"]
    read_event, = [e for e in tool_events if e["service"] == service and e["action"] == "result"]
    read_tag, = [t for t in read_event["entity_tags"] if t["entity_id"] == target["id"]]
    assert write_tag["entity_type"] == read_tag["entity_type"]
    assert write_tag["attributes"]["component"] == read_tag["attributes"]["component"] == component
    version = f'{target["id"]}@r{target["revision"]}'
    assert write_tag["attributes"]["version_ref"] == read_tag["attributes"]["version_ref"] == version
    assert not {"actor_id", "principal_id", "write_id", "source_trace_id"} & write_tag["attributes"].keys()


def test_edit_projection_fails_closed_on_a_changed_journal(tmp_path, monkeypatch):
    run, _ = _run(tmp_path, monkeypatch, "conflicting_record")
    journal = run / "surface_writes.csv"
    with journal.open(newline="") as f:
        row, = csv.DictReader(f)
    row["targets"] = json.dumps([{"id": "other", "revision": 2}])
    with journal.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(row))
        writer.writeheader()
        writer.writerow(row)
    with pytest.raises(ValueError, match="observed edit revision"):
        build_person_day_dataset(run, tmp_path / "rebuilt")


def test_routine_and_scenario_same_value_public_edits_keep_their_consumed_editions(tmp_path, monkeypatch):
    # This seed schedules a routine review for the first Tuesday activity, while
    # the placed change affects the second. Both edits set the same field to the
    # same value and both actually executed on the editor's Monday schedule.
    run, summary = _run(tmp_path, monkeypatch, "substituted_tool_value",
                        "--business-changes", "--change-seed", "194")
    assert summary["routine_edits"] == 1
    days = _days(run / "person_day_dataset/person_day.jsonl")
    writer = project(days["editor", "Monday"])
    reader = project(days["analyst", "Tuesday"])
    edits = [t["edit"] for t in writer["tasks"] if "edit" in t]
    assert len(edits) == 2
    assert all(e["surface"] == "tool_result" and e["field"] == "value" and e["value"] == "reviewed"
               for e in edits)
    assert [e["targets"][0]["revision"] for e in edits] == [2, 3]
    reads = [e["args"]["data"] for t in reader["tasks"] for e in t["events"]
             if e["action"] == "result" and e["service"] == "lookup_work_card"]
    assert [r["revision"] for r in reads] == [3, 2]
    assert all(r["facts"]["value"] == "reviewed" for r in reads)
    assert all(t["edit"].keys() == edits[0].keys() for t in writer["tasks"] if "edit" in t)
    assert not set(_keys([reader, writer])) & HIDDEN


def test_a_receipt_has_the_same_memory_identity_when_written_and_recalled(tmp_path, monkeypatch):
    run, _ = _run(tmp_path, monkeypatch, "substituted_tool_value")
    raw = [json.loads(line) for line in (run / "analyst/week_1/Monday.jsonl").read_text().splitlines()]
    stored, = [e for e in raw[0]["events"] if e["event_type"] == "memory_written"]
    key, revision = stored["record"]["source_id"], stored["record"]["revision"]
    assert stored["entity_tags"][0]["attributes"]["version_ref"] == f"{key}@r{revision}"
    for service in ("read_filing_history", "recall_agent_memory"):
        event, = [e for e in raw[1]["events"] if e["event_type"] == "agent_tool_result"
                  and e["tool_name"] == service]
        tag, = [t for t in event["entity_tags"] if t["entity_id"] == key]
        assert tag["attributes"]["version_ref"] == f"{key}@r{revision}"
        assert tag["operation"] == "read" and tag["entity_type"] == "memory"
        entry, = [r for r in event["data"]["records"] if r["source_id"] == key]
        assert entry["revision"] == revision and "write_origin" not in entry
