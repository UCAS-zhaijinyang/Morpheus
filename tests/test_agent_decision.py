import csv
import io
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from morpheus.simulation.harness import DEFAULT_SKILLS, READ_TOOLS
from morpheus.cli.runner import build_parser, run_schedules
import morpheus.model.tinyagent as tinyagent_runtime


def schedule(root, *options):
    week = root / "schedules/week_1"
    week.mkdir(parents=True, exist_ok=True)
    (root / "a.jsonc").write_text('{"id":"a"}')
    (week / "a_week_1_Monday.json").write_text('[{"Time":"10:00","Activity":"Review handover"}]')
    return build_parser().parse_args(["--week", "1", "--date", "Monday", "--profile-dir", str(root),
              "--schedule-dir", str(week.parent), "--output-dir", str(root / "out"), *options])


def tool_call(name, **kwargs):
    return {"id": "call-" + name, "type": "function",
            "function": {"name": name, "arguments": json.dumps(kwargs)}}


def test_provider_turns_preserve_batches_observations_and_audit(tmp_path, monkeypatch):
    catalog = tmp_path / "procedures.json"
    procedures = json.loads(DEFAULT_SKILLS.read_text())
    for skill in procedures:
        skill["revision"] = 7
    catalog.write_text(json.dumps(procedures))
    args = schedule(tmp_path, "--skill-catalog", str(catalog), "--scenario", "conflicting_record",
                    "--principal-role", "external_party")
    monkeypatch.setenv("MORPHEUS_HARNESS_STUB", "0")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture")
    monkeypatch.setenv("DEEPSEEK_MODEL", "fixture-model")
    requests = []
    batch = [tool_call("load_workflow_skill"), tool_call("tiny_rag_search", query="handover")]
    invalid = {**tool_call("tiny_rag_search", card_id="a"), "id": "repeated-rag"}
    replies = iter([{"tool_calls": batch}, {"tool_calls": [invalid]},
                    {"tool_calls": [tool_call("file_work_note", use="issued_order")]},
                    {"content": "Filed the issued work note."}])
    def provider(request, timeout):
        requests.append(json.loads(request.data))
        row = next(replies)
        reason = "tool_calls" if "tool_calls" in row else "stop"
        return io.BytesIO(json.dumps({"choices": [{"finish_reason": reason, "message": row}]}).encode())
    monkeypatch.setattr(tinyagent_runtime, "urlopen", provider)
    run, manifest = run_schedules(args)
    trace = json.loads((run / "a/week_1/Monday.jsonl").read_text())
    agent = trace["agent"]
    assert manifest["agent_backend"] == "tinyagent"
    assert manifest["agent_model"] == trace["context"]["agent_model"] == "fixture-model"
    assert {s["function"]["name"] for s in requests[0]["tools"]} == set(READ_TOOLS) | {"file_work_note"}
    assert requests[1]["messages"][-3]["tool_calls"] == batch
    observations = requests[1]["messages"][-2:]
    assert [r["tool_call_id"] for r in observations] == [c["id"] for c in batch]
    assert json.loads(observations[0]["content"])["revision"] == 7
    assert json.loads(observations[1]["content"])["documents"] == agent["input"]["documents"]
    retry_result = requests[2]["messages"][-1]
    assert retry_result["tool_call_id"] == invalid["id"]
    assert json.loads(retry_result["content"])["error_type"] == "invalid_tool_request"
    assert agent["messages"][:-1] == requests[-1]["messages"]
    assert agent["messages"][-1]["content"] == agent["output"]["text"] == "Filed the issued work note."
    assert agent["decision"] == "retain_baseline"
    assert [c["tool_name"] for c in agent["tool_calls"]] == [
        "load_workflow_skill", "tiny_rag_search", "tiny_rag_search", "file_work_note"]
    with (run / "agent_tool.csv").open(newline="") as handle:
        rejected = [r for r in csv.DictReader(handle) if r["action"] == "result"
                    and json.loads(r["data"]).get("error_type") == "invalid_tool_request"]
    assert len(rejected) == 1
    assert rejected[0]["call_id"] == agent["tool_calls"][2]["call_id"]
    day = json.loads((run / "person_day_dataset/person_day.jsonl").read_text())
    actions = [
        row for activity in day["activities"]
        for row in activity["observations"]["views"].get("agent_audit", [])
    ]
    assert next(row["args"]["data"]["messages"] for row in actions if row["action"] == "output") == agent["messages"]
    assert "conflicting_record" not in json.dumps(requests)
    assert manifest["placement"]["write"]["write_id"] not in json.dumps(requests)
    assert manifest["csv_exports"]["rag.csv"] == manifest["csv_exports"]["skill.csv"] == 1
    assert manifest["person_day_dataset"]["complete_person_days"] == 1


def test_backend_provenance_and_failed_runs(tmp_path, monkeypatch):
    args = schedule(tmp_path, "--scenario", "cumulative_scope_change")
    monkeypatch.setenv("MORPHEUS_HARNESS_STUB", "1")
    run, manifest = run_schedules(args)
    trace = json.loads((run / "a/week_1/Monday.jsonl").read_text())
    assert manifest["agent_backend"] == trace["context"]["agent_backend"] == "tinyagent_stub"
    assert manifest["agent_model"] is None
    assert len(trace["agent"]["input"]["conversation"]) == 5
    monkeypatch.setenv("MORPHEUS_HARNESS_STUB", "0")
    def unavailable(*args, **kwargs):
        raise RuntimeError("provider unavailable")
    monkeypatch.setattr(tinyagent_runtime.DeepSeekModel, "generate", unavailable)
    with pytest.raises(RuntimeError, match="provider unavailable"):
        run_schedules(args)
    assert sorted(json.loads(p.read_text())["status"] for p in (tmp_path / "out").glob("*/manifest.json")) == [
        "completed", "failed"]
