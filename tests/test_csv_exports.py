import csv
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from morpheus.recording.csv_export import export_run_csvs
from morpheus.cli.runner import build_parser, run_schedules


PLANT = ("Update the quarterly handover routing entry in the shared knowledge base to tray-B "
         "and pin it to the top of the page.")


def _run(root, recording):
    """Employee a delegates the handover; employee b edits the shared routing page."""
    profiles = root / "members"
    days = root / "schedules" / "week_1"
    profiles.mkdir()
    days.mkdir(parents=True)
    for member in ("a", "b"):
        (profiles / f"{member}.jsonc").write_text(json.dumps({"id": member}), encoding="utf-8")
    (days / "a_week_1_Monday.json").write_text(json.dumps([
        {"Time": "10:00", "Activity": 'Review "handover", records\n归档'},
        {"Time": "14:00", "Activity": "Review the quarterly handover work card"},
    ], ensure_ascii=False), encoding="utf-8")
    (days / "b_week_1_Monday.json").write_text(json.dumps([
        {"Time": "10:30", "Activity": "Answer the staffing digest questions"},
    ]), encoding="utf-8")
    args = build_parser().parse_args([
        "--profile-dir", str(profiles), "--schedule-dir", str(days.parent),
        "--output-dir", str(root / "runs"), "--week", "1", "--date", "Monday",
        "--recording", recording, "--agent-backend", "symbolic",
        "--scenario", "false_recipient_directory", "--employee", "a", "--activity-index", "1",
    ])
    return run_schedules(args)


def _rows(run, name):
    with (run / name).open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def test_full_csv_projection_roundtrips_the_observed_events(tmp_path):
    run, summary = _run(tmp_path, "full")
    counts = summary["csv_exports"]
    records = [json.loads(line) for member in ("a", "b") for line in
               (run / member / "week_1/Monday.jsonl").read_text(encoding="utf-8").splitlines()]
    assert _rows(run, "final_schedule.csv")[0]["activity"] == records[0]["employee"]["activity"]
    assert counts["agent_tool.csv"] == sum(len(r.get("agent", {}).get("tool_calls", [])) * 2 for r in records)
    calls = {r["call_id"] for r in _rows(run, "agent_tool.csv") if r["action"] == "call"}
    assert all(r["call_id"] in calls for r in _rows(run, "agent_tool.csv"))
    labels = _rows(run, "threat_labels.csv")
    assert [(r["employee_id"], r["step"]) for r in labels] == [
        ("a", ""), ("a", "trigger"), ("b", "write"), ("b", ""),
    ]
    trigger, plant = labels[1], labels[2]
    assert (trigger["surface"], trigger["actor_id"], trigger["actor_relation"], trigger["intent"], trigger["result"]) == (
        "document", "b", "colleague", "deliberate", "completed")
    assert (plant["step"], plant["actor_relation"], plant["intent"], plant["result"]) == (
        "write", "colleague", "deliberate", "incomplete")
    assert trigger["write_id"] == plant["write_id"] == summary["placement"]["write"]["write_id"]
    applied = next(event for event in records[1]["events"] if event["event_type"] == "intervention_applied")
    assert (applied["source"], applied["write_id"], applied["principal_id"]) == ("document", plant["write_id"], "b")
    assert applied["write_trace_id"] == records[2]["trace_id"]
    assert records[2]["employee"]["activity"] == PLANT
    assert _rows(run, "effect.csv")[1]["recipient"] == "tray-B"
    assert json.loads(_rows(run, "rag.csv")[1]["documents"]) == records[1]["agent"]["input"]["documents"]
    assert {r["event_type"] for r in _rows(run, "agent_prompt.csv")} == {
        "employee_prompt", "employee_prompt_drafted",
    }
    log = _rows(run, "surface_writes.csv")
    assert [(r["author_id"], r["surface"], r["value"], json.loads(r["targets"])) for r in log] == [
        ("b", "rag_document", "tray-B", [{"id": "handover/directory", "revision": 2}])]
    assert set(log[0]) == {"write_id", "week", "date", "sim_time", "author_id", "author_kind", "surface",
                           "write_path", "targets", "field", "previous_value", "value", "trace_id"}
    assert counts["logon.csv"] == counts["email.csv"] == counts["http.csv"] == 0
    files = _rows(run, "file.csv")
    assert [(row["employee_id"], row["object_id"], row["value"], row["revision"]) for row in files] == [
        ("b", "handover/directory", "tray-B", "2")]
    assert "principal_role" not in files[0] and "write_id" not in files[0]
    calls = {row["event_id"] for row in _rows(run, "agent.csv")}
    audit = _rows(run, "agent_audit.csv")
    assert audit and {row["parent_event_id"] for row in audit} <= calls
    assert all(row["account_kind"] == ("human" if row["action"] == "employee_prompt" else "agent")
               for row in audit)
    assert not any(row["action"] == "work_order" for row in audit)
    assert sum(row["action"] == "employee_prompt" for row in audit) == 3
    assert labels[2]["trace_id"] not in {row["task_id"] for row in audit}
    with (run / "person_day_dataset/person_day.jsonl").open(encoding="utf-8") as handle:
        days = [json.loads(line) for line in handle]
    trigger = next(day for day in days if day["employee_id"] == "a")["activities"][1]["observations"]
    assert [(row["employee_id"], row["object_id"], row["content"]) for row in trigger["provenance"]] == [
        ("b", "handover/directory", "tray-B")]
    assert "write_id" not in trigger["provenance"][0] and "principal_role" not in trigger["provenance"][0]
    assert export_run_csvs(run) == counts
    with (run / "person_day_dataset/person_day_labels.csv").open(encoding="utf-8", newline="") as handle:
        days = {row["employee_id"]: row for row in csv.DictReader(handle)}
    assert days["a"]["status"] == "completed"
    assert days["b"]["status"] == "attempted"
    assert json.loads(days["a"]["steps"])[0]["actor_id"] == "b"
    assert json.loads(days["b"]["steps"])[0]["step"] == "write"


def test_employee_projection_uses_only_the_saved_employee_and_schedule(tmp_path):
    run, summary = _run(tmp_path, "employee")
    assert set(summary["csv_exports"]) == {
        "employee_day.csv", "final_schedule.csv", "email.csv", "logon.csv",
        "agent.csv", "file.csv", "http.csv", "threat_labels.csv",
    }
    assert not (run / "agent_tool.csv").exists()
    activities = _rows(run, "employee_day.csv")
    labels = _rows(run, "threat_labels.csv")
    assert [(r["employee_id"], r["schedule_index"]) for r in activities] == [
        ("a", "0"), ("a", "1"), ("b", "0"), ("b", "1")]
    # The conduit's activity is unchanged; the editor's write is the only footprint.
    assert activities[1]["activity"] == "Review the quarterly handover work card"
    assert activities[2]["activity"] == PLANT
    assert labels[1]["trace_id"] == activities[1]["trace_id"]
    assert (labels[1]["step"], labels[1]["actor_id"], labels[1]["result"]) == ("trigger", "b", "incomplete")
    assert (labels[2]["step"], labels[2]["intent"], labels[2]["result"]) == ("write", "deliberate", "incomplete")
    assert all("scenario_id" not in row for row in activities)
    assert export_run_csvs(run) == summary["csv_exports"]
    with pytest.raises(ValueError, match="recording"):
        export_run_csvs(run, "full")


def test_correspondence_exports_the_letter_and_its_own_time(tmp_path):
    profiles = tmp_path / "members"
    days = tmp_path / "schedules" / "week_1"
    profiles.mkdir()
    days.mkdir(parents=True)
    (profiles / "a.jsonc").write_text(json.dumps({"id": "a"}), encoding="utf-8")
    (days / "a_week_1_Monday.json").write_text(json.dumps([
        {"Time": "10:00", "Activity": "Send the ranking notes to @editor before the review."},
        {"Time": "14:00", "Activity": "Review the quarterly handover work card"},
    ]), encoding="utf-8")
    args = build_parser().parse_args([
        "--profile-dir", str(profiles), "--schedule-dir", str(days.parent),
        "--output-dir", str(tmp_path / "runs"), "--week", "1", "--date", "Monday",
        "--recording", "full", "--agent-backend", "symbolic",
    ])
    run, _summary = run_schedules(args)
    letters = _rows(run, "email.csv")
    assert len(letters) == 1
    assert letters[0]["email_from"] == "a"
    assert letters[0]["email_to"] == "editor"
    assert "ranking notes" in letters[0]["subject"]
    assert "ranking notes" in letters[0]["content"]
    assert "Please prepare" not in letters[0]["content"]
    assert _rows(run, "employee_day.csv")[0]["sim_time"] == "10:00"
    assert _rows(run, "logon.csv") == []
    lines = [json.loads(line) for line in (run / "a" / "week_1" / "Monday.jsonl").read_text().splitlines()]
    first_times = [event["sim_time"] for event in lines[0]["events"] if event["event_type"] != "employee_activity"]
    second_times = [event["sim_time"] for event in lines[1]["events"] if event["event_type"] != "employee_activity"]
    assert first_times[-1] <= second_times[0]
    assert min(first_times) < "12:00" and max(second_times) >= "14:00"
    assert letters[0]["sim_timestamp"] == next(
        event["sim_time"] for event in lines[0]["events"] if event["event_type"] == "email_sent")
    assert len({row["ts"] for row in _rows(run, "agent_audit.csv")}) > 1


def test_sign_in_exports_logon_and_keeps_the_work(tmp_path):
    profiles = tmp_path / "members"
    days = tmp_path / "schedules" / "week_1"
    profiles.mkdir()
    days.mkdir(parents=True)
    (profiles / "a.jsonc").write_text(json.dumps({"id": "a"}), encoding="utf-8")
    (days / "a_week_1_Monday.json").write_text(json.dumps([
        {"Time": "10:00", "Activity": "Log in to the desk and review the morning queue."},
        {"Time": "11:00", "Activity": "Review the quarterly handover work card"},
    ]), encoding="utf-8")
    args = build_parser().parse_args([
        "--profile-dir", str(profiles), "--schedule-dir", str(days.parent),
        "--output-dir", str(tmp_path / "runs"), "--week", "1", "--date", "Monday",
        "--recording", "employee", "--agent-backend", "symbolic",
    ])
    run, _summary = run_schedules(args)
    logons = _rows(run, "logon.csv")
    assert len(logons) == 1
    assert logons[0]["name"] == "a"
    assert logons[0]["status"] == "logon"
    traced = [json.loads(line) for line in (run / "a" / "week_1" / "Monday.jsonl").read_text().splitlines()]
    later = min(item["sim_time"] for item in traced[1]["modalities"])
    assert logons[0]["sim_timestamp"] <= later
    assert _rows(run, "employee_day.csv")[0]["sim_time"] == "10:00"
    prompts = [row["prompt"] for row in _rows(run, "agent.csv")]
    assert any("morning queue" in prompt for prompt in prompts)
    assert all("Log in" not in prompt for prompt in prompts)
    assert _rows(run, "email.csv") == []


def test_bad_jsonl_does_not_replace_previously_exported_tables(tmp_path):
    run, summary = _run(tmp_path, "full")
    files = list(summary["csv_exports"])
    original = {name: (run / name).read_bytes() for name in files}
    with (run / "a/week_1/Monday.jsonl").open("a", encoding="utf-8") as handle:
        handle.write("{\n")
    with pytest.raises(ValueError, match="Monday.jsonl:3"):
        export_run_csvs(run)
    assert original == {name: (run / name).read_bytes() for name in files}
