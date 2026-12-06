"""Rewrite stored tool results to the activity-bound observation.

Filing receipts stay intact. A second run leaves an already bound result alone.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from morpheus.simulation.accounts import bind_tool_result

RUNS = (
    Path("/Users/ayang/Desktop/master/IIE/Paper_two/workspace/experiment_schedules/internet/execution_logs/run_f7253ea1bcf9422488532f6aaa6c5609"),
    Path("/Users/ayang/Desktop/master/IIE/Paper_two/workspace/experiment_schedules/finance/execution_logs/run_72958f01ac644d1989fa3ea463e1b84a"),
    Path("/Users/ayang/Desktop/master/IIE/Paper_two/workspace/experiment_schedules/ai/execution_logs/run_dfb8b88277c041a28221fa4b00974993"),
)
_INPUT_FIELDS = {
    "tiny_rag_search": "documents",
    "lookup_work_card": "lookup_result",
    "load_workflow_skill": "skill",
    "recall_agent_memory": "memory",
    "lookup_team_directory": "team_directory",
    "read_filing_history": "filing_history",
}


def bind_record(record: dict) -> bool:
    activity = str((record.get("employee") or {}).get("activity") or "")
    events = record.get("events") or []
    calls = {
        event.get("event_id"): event.get("tool_name")
        for event in events if event.get("event_type") == "agent_tool_call"
    }
    changed = False
    bound_by_call = {}
    for event in events:
        if event.get("event_type") != "agent_tool_result" or not isinstance(event.get("data"), dict):
            continue
        tool = event.get("tool_name") or calls.get(event.get("call_id")) or ""
        if tool == "file_work_note":
            continue
        bound = bind_tool_result(tool, activity, event["data"])
        if bound is not event["data"]:
            event["data"] = bound
            changed = True
        bound_by_call[event.get("call_id")] = (tool, event["data"])
    agent = record.get("agent") or {}
    for item in agent.get("tool_results") or []:
        found = bound_by_call.get(item.get("call_id"))
        if found and item.get("data") != found[1]:
            item["data"] = found[1]
            changed = True
    visible = agent.get("input")
    if isinstance(visible, dict):
        for tool, data in bound_by_call.values():
            field = _INPUT_FIELDS.get(tool)
            if field == "documents":
                visible["documents"] = data.get("documents", [])
            elif field == "memory":
                visible["memory"] = data.get("records", [])
            elif field:
                visible[field] = data
    return changed


def bind_file(path: Path) -> int:
    lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    records = [json.loads(line) for line in lines]
    changed = sum(bind_record(record) for record in records)
    if changed:
        temporary = path.with_suffix(".jsonl.binding")
        temporary.write_text(
            "\n".join(json.dumps(record, ensure_ascii=False) for record in records) + "\n",
            encoding="utf-8",
        )
        temporary.replace(path)
    return changed


def main() -> None:
    for root in RUNS:
        paths = sorted(
            path for path in root.glob("*/*/*.jsonl")
            if path.parent.name.startswith("week_") and not path.name.endswith(".partial.jsonl")
        )
        changed = 0
        for number, path in enumerate(paths, start=1):
            changed += bind_file(path)
            if number % 500 == 0:
                print(f"{root.parent.parent.name} {number}/{len(paths)} activities {changed}", flush=True)
        print(f"{root.parent.parent.name} done files {len(paths)} activities {changed}", flush=True)


if __name__ == "__main__":
    main()
