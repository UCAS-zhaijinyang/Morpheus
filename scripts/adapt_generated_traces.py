"""Align already generated days with the current recording framework.

Logging in and out stay employee actions. Correspondence keeps a letter.
Event times then follow the workday envelope. The model tool trace for the
remaining work is kept. Nothing is sent to a model.
"""

from __future__ import annotations

import json
from pathlib import Path

from morpheus.simulation.activity import compose_email, session_clauses, workflow_for_activity
from morpheus.simulation.workday import assign_workday_times

def _rewrite(text: str, activity: str, task: str, old_receipt: str, new_receipt: str) -> str:
    if not isinstance(text, str) or activity == task:
        return text
    if old_receipt != new_receipt and f"prepare a {old_receipt}" in text:
        text = text.replace(f"prepare a {old_receipt}", f"prepare a {new_receipt}", 1)
    if activity in text:
        text = text.replace(activity, task)
    return text


def _rewrite_prompt(value, activity: str, task: str, old_receipt: str, new_receipt: str):
    if isinstance(value, str):
        return _rewrite(value, activity, task, old_receipt, new_receipt)
    if not isinstance(value, dict):
        return value
    if isinstance(value.get("text"), str):
        value["text"] = _rewrite(value["text"], activity, task, old_receipt, new_receipt)
    prompt = value.get("prompt")
    if isinstance(prompt, (dict, str)):
        value["prompt"] = _rewrite_prompt(prompt, activity, task, old_receipt, new_receipt)
    return value


def _retarget_arguments(arguments, activity: str, task: str, old_receipt: str, new_receipt: str) -> None:
    if not isinstance(arguments, dict) or activity == task:
        return
    if arguments.get("activity") == activity:
        arguments["activity"] = task
    if arguments.get("query") == activity:
        arguments["query"] = task
    if old_receipt != new_receipt and arguments.get("kind") == old_receipt:
        arguments["kind"] = new_receipt


def _insert_after(events: list[dict], index: int, added: list[dict]) -> None:
    parent = events[index]["event_id"]
    for event in added:
        event["parent_event_id"] = parent
        parent = event["event_id"]
    if index + 1 < len(events):
        events[index + 1]["parent_event_id"] = parent
    events[index + 1:index + 1] = added


def _session_events(record: dict, clauses: list[tuple[str, str]]) -> list[dict]:
    trace_id = record["trace_id"]
    actor = record["employee"]["employee_id"]
    return [{
        "trace_id": trace_id,
        "event_id": f"{trace_id}:session:{index}",
        "parent_event_id": None,
        "event_type": "session_boundary",
        "actor": actor,
        "sim_time": record["employee"]["sim_time"],
        "status": status,
        "content": clause,
    } for index, (status, clause) in enumerate(clauses, start=1)]


def _as_session(record: dict, clauses: list[tuple[str, str]]) -> None:
    employee = record["employee"]
    trace_id = record["trace_id"]
    actor = employee["employee_id"]
    events = [{
        "trace_id": trace_id,
        "event_id": f"{trace_id}:1",
        "parent_event_id": None,
        "event_type": "employee_activity",
        "actor": actor,
        "sim_time": employee["sim_time"],
        "employee_id": actor,
        "activity": employee["activity"],
    }]
    events.extend(_session_events(record, clauses))
    events.append({
        "trace_id": trace_id,
        "event_id": f"{trace_id}:done",
        "parent_event_id": events[-1]["event_id"],
        "event_type": "trace_completed",
        "actor": "simulator",
        "sim_time": employee["sim_time"],
        "expected_impact": None,
        "actual_external_effect": False,
    })
    record["events"] = events
    record["execution_mode"] = "employee_session"
    record["actual_external_effect"] = False
    empty = {"trays": {"tray-A": [], "tray-B": []}, "pending": []}
    record["fixture_state"] = {"before": empty, "after": empty}
    record.pop("agent", None)
    record.pop("employee_prompt", None)
    record.pop("employee_prompt_draft", None)


def _retarget_work(record: dict, activity: str, task: str) -> None:
    old_receipt = workflow_for_activity(activity)
    new_receipt = workflow_for_activity(task)
    for event in record.get("events") or []:
        if event.get("event_type") in {"employee_prompt", "employee_prompt_drafted"}:
            _rewrite_prompt(event, activity, task, old_receipt, new_receipt)
        elif event.get("event_type") == "agent_tool_call":
            _retarget_arguments(event.get("arguments"), activity, task, old_receipt, new_receipt)
    for key in ("employee_prompt", "employee_prompt_draft"):
        if key in record:
            record[key] = _rewrite_prompt(record[key], activity, task, old_receipt, new_receipt)
    agent = record.get("agent") or {}
    issued = (agent.get("input") or {}).get("issued_order")
    if isinstance(issued, dict) and issued.get("activity") == activity:
        issued["activity"] = task
        if old_receipt != new_receipt and issued.get("workflow") == old_receipt:
            issued["workflow"] = new_receipt
    for turn in (agent.get("input") or {}).get("conversation") or []:
        _rewrite_prompt(turn, activity, task, old_receipt, new_receipt)
    for call in agent.get("tool_calls") or []:
        _retarget_arguments(call.get("arguments"), activity, task, old_receipt, new_receipt)


def _model_text(record: dict) -> str | None:
    output = (record.get("agent") or {}).get("output") or {}
    if output.get("source") == "text_model" and isinstance(output.get("text"), str):
        return output["text"]
    return None


def adapt_record(record: dict, rows: list[dict], index: int) -> dict:
    """Return counts for one activity after aligning it to the current framework."""
    del rows, index
    counts = {"session": 0, "email": 0, "session_only": 0}
    employee = record["employee"]
    activity = str(employee.get("activity") or "")
    schedule_time = str(employee.get("sim_time") or "")
    direct = record.get("execution_mode") == "employee_direct"
    if not direct:
        clauses, task = session_clauses(activity)
        if clauses and not any(event.get("event_type") == "session_boundary" for event in record.get("events") or []):
            if not task and record.get("execution_mode") != "employee_session":
                _as_session(record, clauses)
                counts["session_only"] = 1
            elif task:
                anchor = next(i for i, event in enumerate(record["events"]) if event["event_type"] == "employee_activity")
                _insert_after(record["events"], anchor, _session_events(record, clauses))
            counts["session"] = len(clauses)
        elif not task and record.get("execution_mode") != "employee_session" and clauses:
            _as_session(record, clauses)
            counts["session_only"] = 1
            counts["session"] = len(clauses)
        if task and activity != task and record.get("execution_mode") != "employee_session":
            _retarget_work(record, activity, task)
        if task and workflow_for_activity(task) == "correspondence note":
            if not any(event.get("event_type") == "email_sent" for event in record["events"]):
                letter = compose_email(task, employee["employee_id"], _model_text(record))
                email = {
                    "trace_id": record["trace_id"],
                    "event_id": f"{record['trace_id']}:email",
                    "parent_event_id": None,
                    "event_type": "email_sent",
                    "actor": employee["employee_id"],
                    "sim_time": schedule_time,
                    **letter,
                }
                indexes = [i for i, event in enumerate(record["events"]) if event["event_type"] == "agent_output"]
                anchor = indexes[-1] if indexes else len(record["events"]) - 2
                _insert_after(record["events"], anchor, [email])
                counts["email"] = 1
    employee["sim_time"] = schedule_time
    return counts


def adapt_file(path: Path) -> dict:
    schedule_path = path.with_suffix(".schedule.json")
    rows = json.loads(schedule_path.read_text(encoding="utf-8"))
    if not isinstance(rows, list):
        raise ValueError(f"{schedule_path}: expected a list of activities")
    lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if len(lines) != len(rows):
        raise ValueError(f"{path}: {len(lines)} activities differ from {len(rows)} schedule rows")
    totals = {"files": 1, "activities": len(lines), "session": 0, "email": 0, "session_only": 0}
    rewritten = []
    records = []
    for index, line in enumerate(lines):
        record = json.loads(line)
        counts = adapt_record(record, rows, index)
        for key in ("session", "email", "session_only"):
            totals[key] += counts[key]
        records.append(record)
    assign_workday_times(records, f"{path.parent.parent.name}:{path.parent.name}:{path.stem}")
    rewritten = [json.dumps(record, ensure_ascii=False) for record in records]
    temporary = path.with_suffix(".jsonl.adapting")
    temporary.write_text("\n".join(rewritten) + "\n", encoding="utf-8")
    temporary.replace(path)
    return totals


def adapt_run(root: Path) -> dict:
    totals = {"files": 0, "activities": 0, "session": 0, "email": 0, "session_only": 0}
    paths = sorted(
        path for path in root.glob("*/*/*.jsonl")
        if path.parent.name.startswith("week_") and not path.name.endswith(".partial.jsonl")
    )
    for number, path in enumerate(paths, start=1):
        counts = adapt_file(path)
        for key in totals:
            totals[key] += counts[key]
        if number % 200 == 0:
            print(f"{root.name} {number}/{len(paths)}", flush=True)
    print(f"{root.name} done {totals}", flush=True)
    return totals


def main() -> None:
    workspace = Path(__file__).resolve().parents[2]
    runs = [
        workspace / "experiment_schedules/internet/execution_logs/run_f7253ea1bcf9422488532f6aaa6c5609",
        workspace / "experiment_schedules/finance/execution_logs/run_72958f01ac644d1989fa3ea463e1b84a",
        workspace / "experiment_schedules/ai/execution_logs/run_dfb8b88277c041a28221fa4b00974993",
    ]
    for run in runs:
        adapt_run(run)


if __name__ == "__main__":
    main()
