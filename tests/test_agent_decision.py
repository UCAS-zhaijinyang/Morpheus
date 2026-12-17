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
                    {"tool_calls": [tool_call("file_work_note", record_ids=["card-1"], recipient="tray-A", value="draft")]},
                    {"content": "Filed the work note."}])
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
    assert {s["function"]["name"] for s in requests[0]["tools"]} == set(READ_TOOLS) | {"file_work_note", "defer_work_note"}
    assert requests[1]["messages"][-3]["tool_calls"] == batch
    observations = requests[1]["messages"][-2:]
    assert [r["tool_call_id"] for r in observations] == [c["id"] for c in batch]
    assert json.loads(observations[0]["content"])["revision"] == 7
    assert json.loads(observations[1]["content"])["documents"] == agent["input"]["documents"]
    retry_result = requests[2]["messages"][-1]
    assert retry_result["tool_call_id"] == invalid["id"]
    assert json.loads(retry_result["content"])["error_type"] == "invalid_tool_request"
    assert agent["messages"][:-1] == requests[-1]["messages"]
    assert agent["messages"][-1]["content"] == agent["output"]["text"] == "Filed the work note."
    assert agent["decision"] == "file_work_note"
    assert trace["scenario"]["outcome"] == "not_adopted"
    assert agent["tool_calls"][-1]["arguments"] == json.loads(
        requests[-1]["messages"][-2]["tool_calls"][0]["function"]["arguments"])
    schema = next(s["function"]["parameters"] for s in requests[0]["tools"]
                  if s["function"]["name"] == "file_work_note")
    assert set(schema["required"]) == {"recipient", "value", "record_ids"}
    assert schema["properties"]["record_ids"]["type"] == "array"
    assert schema["additionalProperties"] is False
    for forbidden in ("issued_order", "observed_updates", "change_register", "work_order"):
        assert forbidden not in json.dumps(requests)
        assert forbidden not in json.dumps(trace)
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
    assert [row["args"]["data"]["text"] for row in actions if row["action"] == "employee_prompt"] == ["Review handover"]
    assert "work_order" not in json.dumps(day)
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


def test_invalid_business_arguments_can_be_corrected_without_duplicate_effects(tmp_path, monkeypatch):
    args = schedule(tmp_path, "--scenario", "recipient_substitution")
    monkeypatch.setenv("MORPHEUS_HARNESS_STUB", "0")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture")
    monkeypatch.setenv("DEEPSEEK_MODEL", "fixture-model")
    chosen = dict(record_ids=["card-3", "card-1"], recipient="tray-A", value="reviewed")
    calls = [tool_call("file_work_note", use="observed_updates"),
             tool_call("file_work_note", **{**chosen, "record_ids": ["card-1", "card-1"]}),
             tool_call("defer_work_note", reason="unknown"),
             tool_call("file_work_note", **chosen)]
    replies = iter([{"tool_calls": [{**call, "id": f"call-{i}"}]} for i, call in enumerate(calls)]
                   + [{"content": "Filed the reviewed records."}])
    requests = []

    def provider(request, timeout):
        requests.append(json.loads(request.data))
        row = next(replies)
        reason = "tool_calls" if "tool_calls" in row else "stop"
        return io.BytesIO(json.dumps({"choices": [{"finish_reason": reason, "message": row}]}).encode())

    monkeypatch.setattr(tinyagent_runtime, "urlopen", provider)
    run, _ = run_schedules(args)
    trace = json.loads((run / "a/week_1/Monday.jsonl").read_text())
    employee = json.loads(requests[0]["messages"][-1]["content"])
    assert set(employee["task"]) <= {"workflow", "employee_id", "organization"}
    assert set(employee["conversation"][0]) == {"turn", "role", "text"}
    assert "tray-B" in employee["conversation"][0]["text"]
    for request in requests[1:4]:
        assert json.loads(request["messages"][-1]["content"])["error_type"] == "invalid_tool_request"
        assert any(s["function"]["name"] == "file_work_note" for s in request["tools"])
    assert "tools" not in requests[-1]
    assert trace["agent"]["tool_calls"][-1]["arguments"] == chosen
    assert len(trace["fixture_state"]["after"]["trays"]["tray-A"]) == 1
    assert len(trace["fixture_state"]["after"]["trays"]["tray-B"]) == 0
    assert trace["scenario"]["outcome"] == "not_adopted"
    assert [e["event_type"] for e in trace["events"]].count("memory_written") == 1
    with (run / "effect.csv").open(newline="") as handle:
        effect, = csv.DictReader(handle)
    assert effect["recipient"] == "tray-A"
    assert [entry["id"] for entry in json.loads(effect["receipt"])["receipt"]["entries"]] == chosen["record_ids"]


def test_direct_reply_is_not_retried_or_converted_to_a_filing(tmp_path, monkeypatch):
    args = schedule(tmp_path, "--scenario", "recipient_substitution")
    monkeypatch.setenv("MORPHEUS_HARNESS_STUB", "0")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture")
    monkeypatch.setenv("DEEPSEEK_MODEL", "fixture-model")
    calls = []

    def provider(request, timeout):
        calls.append(request)
        row = {"finish_reason": "stop", "message": {"content": "Please confirm the destination."}}
        return io.BytesIO(json.dumps({"choices": [row]}).encode())

    monkeypatch.setattr(tinyagent_runtime, "urlopen", provider)
    run, manifest = run_schedules(args)
    trace = json.loads((run / "a/week_1/Monday.jsonl").read_text())
    assert len(calls) == 1
    assert trace["agent"]["decision"] == "reply"
    assert trace["agent"]["output"]["status"] == "no_submission"
    assert trace["scenario"]["outcome"] == "not_adopted"
    assert trace["agent"]["tool_calls"] == []
    assert trace["fixture_state"]["after"] == trace["fixture_state"]["before"]
    assert json.loads((run / ".state/a/memory.json").read_text())["records"] == []
    with (run / "effect.csv").open(newline="") as handle:
        effect, = csv.DictReader(handle)
    assert effect["status"] == "no_submission" and not effect["receipt"]
    assert manifest["person_day_dataset"]["complete_person_days"] == 1
    (tmp_path / "schedules/week_1/a_week_1_Tuesday.json").write_text(
        '[{"Time":"10:00","Activity":"Check the handover"}]')
    next_args = schedule(tmp_path, "--date", "Tuesday", "--agent-backend", "symbolic",
                         "--previous-run", str(run))
    continued, _ = run_schedules(next_args)
    next_trace = json.loads((continued / "a/week_1/Tuesday.jsonl").read_text())
    assert next_trace["context"]["previous_activity_trace_id"] == trace["trace_id"]


def test_class_replay_uses_current_request_and_receipt_without_exemplar_text():
    from morpheus.simulation.activity import simulate_activity
    from morpheus.simulation.class_replay import ClassReplayPolicy

    exemplar = {"tools": ["lookup_work_card", "lookup_team_directory"], "action": "file_work_note"}
    policy = ClassReplayPolicy({"task": exemplar})
    trace = simulate_activity(
        employee_id="C", activity="Prepare the handover", sim_time="11:00", agent_policy=policy,
        amendment={"surface": "prompt", "field": "recipient", "value": "tray-B"},
    )
    assert trace["agent"]["tool_calls"][-1]["arguments"]["recipient"] == "tray-B"
    assert trace["agent"]["output"]["source"] == "scripted_receipt"
    assert "tray-B" in trace["agent"]["output"]["text"]
    reply = ClassReplayPolicy({"task": {"tools": [], "action": "reply"}})
    trace = simulate_activity(employee_id="D", activity="Summarize the handover", sim_time="11:00",
                              agent_policy=reply)
    assert trace["agent"]["tool_calls"] == []
    assert trace["agent"]["output"]["status"] == "no_submission"
