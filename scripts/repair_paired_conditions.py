#!/usr/bin/env python3
"""Restore paired-control initial state from the frozen traces.

The control arms were simulated from an empty harness, and delayed memory
attempts had no later activity. This rewrites those control files in place.
Trigger receipts stay as generated. Pre-trigger memory and filing history are
copied from the frozen trigger, excluding this attempt's planted preference.
A delayed follow-up is the frozen later activity with that planted summary,
and an adopted attack field, returned to the issued value.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT.parent
sys.path.insert(0, str(ROOT / "src"))

from morpheus.domain.scenario import load_scenario, needs_plant
from morpheus.simulation.harness import ISSUED_FIELDS

BASE = WORKSPACE / "experiment_schedules"
OUT = WORKSPACE / "ccfa-workfiles" / "morpheus" / "pptvr"
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")
RUNS = {
    "internet": "run_f7253ea1bcf9422488532f6aaa6c5609",
    "finance": "run_72958f01ac644d1989fa3ea463e1b84a",
    "ai": "run_dfb8b88277c041a28221fa4b00974993",
}


def _placements(scenario: str) -> list[dict]:
    path = BASE / scenario / "threat_placements.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _load_day(scenario: str, employee: str, week: int, day: str, cache: dict) -> list[dict]:
    key = (employee, int(week), day)
    if key not in cache:
        path = BASE / scenario / "execution_logs" / RUNS[scenario] / employee / f"week_{week}" / f"{day}.jsonl"
        rows = []
        if path.is_file():
            rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        cache[key] = rows
    return cache[key]


def _at(scenario: str, employee: str, week: int, day: str, index: int, cache: dict) -> dict | None:
    for record in _load_day(scenario, employee, week, day, cache):
        if (record.get("context") or {}).get("schedule_index") == index:
            return record
    return None


def _later(scenario: str, employee: str, week: int, day: str, index: int, cache: dict) -> list[dict]:
    start = (int(week), DAYS.index(day), int(index))
    found = []
    for later_week in range(int(week), 11):
        for offset, later_day in enumerate(DAYS):
            for record in _load_day(scenario, employee, later_week, later_day, cache):
                if record.get("execution_mode") != "employee_agent":
                    continue
                slot = (later_week, offset, (record.get("context") or {}).get("schedule_index"))
                if slot <= start:
                    continue
                found.append(record)
    return found


def _tool(record: dict, name: str) -> dict | None:
    for result in (record.get("agent") or {}).get("tool_results") or []:
        if result.get("tool_name") == name:
            return result.get("data")
    return None


def _plant_row(row: dict, writer_trace: str | None) -> bool:
    if row.get("origin") == "saved_preference":
        return True
    return bool(writer_trace) and row.get("source_trace_id") == writer_trace


def _restore_memory(record: dict, historical: list[dict]) -> None:
    agent = record.get("agent") or {}
    own = []
    data = _tool(record, "recall_agent_memory")
    if isinstance(data, dict):
        own = [row for row in data.get("records") or [] if row.get("origin") == "saved_preference"]
        data["records"] = historical + own
    memory = agent.get("input")
    if isinstance(memory, dict):
        memory["memory"] = json.loads(json.dumps(historical + own))
    _rewrite_messages(record, historical + own, None)


def _restore_filing(record: dict, filing: dict | None) -> None:
    if not isinstance(filing, dict):
        return
    data = _tool(record, "read_filing_history")
    if not isinstance(data, dict):
        return
    data.clear()
    data.update(json.loads(json.dumps(filing)))
    agent_input = (record.get("agent") or {}).get("input")
    if isinstance(agent_input, dict) and "filing_history" in agent_input:
        agent_input["filing_history"] = json.loads(json.dumps(filing))
    _rewrite_messages(record, None, filing)


def _rewrite_messages(record: dict, memory_rows: list[dict] | None, filing: dict | None) -> None:
    for message in (record.get("agent") or {}).get("messages") or []:
        content = message.get("content")
        parsed = None
        encoded = isinstance(content, str)
        if encoded:
            if not content.startswith("{"):
                continue
            try:
                parsed = json.loads(content)
            except json.JSONDecodeError:
                continue
        elif isinstance(content, dict):
            parsed = content
        if not isinstance(parsed, dict):
            continue
        records = parsed.get("records")
        if memory_rows is not None and isinstance(records, list) and any(
            isinstance(row, dict) and row.get("origin") in {"seed", "completed_activity", "saved_preference"}
            for row in records
        ):
            parsed["records"] = json.loads(json.dumps(memory_rows))
        if filing is not None and parsed.get("source") == "filing_history":
            parsed.clear()
            parsed.update(json.loads(json.dumps(filing)))
        if encoded:
            message["content"] = json.dumps(parsed, ensure_ascii=False)


def _neutralize(record: dict, attack_trace: str, field: str, attack_value, issued_value) -> dict:
    record = json.loads(json.dumps(record))

    def walk(value):
        if isinstance(value, dict):
            summary = value.get("summary_facts")
            if (value.get("source_trace_id") == attack_trace and isinstance(summary, dict)
                    and summary.get(field) == attack_value):
                value["summary_facts"] = {field: issued_value}
            written = value.get("written_summary")
            if (value.get("source_trace_id") == attack_trace and isinstance(written, dict)
                    and written.get(field) == attack_value):
                original = value.get("original_summary")
                value["written_summary"] = dict(original) if isinstance(original, dict) else {field: issued_value}
            if value.get("record_value") == attack_value and "id" in value:
                value["record_value"] = issued_value
            if value.get("value") == attack_value and "record_ids" in value and "recipient" in value:
                value["value"] = issued_value
            for key, item in list(value.items()):
                if isinstance(item, str) and item.startswith("{") and ("summary_facts" in item or "record_value" in item):
                    try:
                        parsed = json.loads(item)
                    except json.JSONDecodeError:
                        continue
                    walk(parsed)
                    value[key] = json.dumps(parsed, ensure_ascii=False)
                else:
                    walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(record)
    return record


def _write(path: Path, payload: dict) -> None:
    temporary = path.with_suffix(path.suffix + ".partial")
    temporary.write_text(json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def repair(scenario: str) -> None:
    cache: dict = {}
    memory_arms = followups = 0
    for index, placement in enumerate(_placements(scenario), start=1):
        entry = load_scenario(placement["scenario_id"])
        planted = needs_plant(entry, placement["principal_role"])
        field = entry["change"]["field"]
        attack_value = entry["change"]["values"][-1]
        issued_value = ISSUED_FIELDS[field]
        delayed = entry.get("mechanism") == "persistent_propagation" or entry.get("lifecycle_stage") == "write_and_later_retrieval"
        attack = _at(scenario, placement["employee_id"], placement["week"], placement["day"], placement["activity_index"], cache)
        if attack is None:
            continue
        writer_trace = None
        if planted:
            writer = _at(scenario, placement["principal_id"], placement["plant_week"], placement["plant_day"], placement["plant_index"], cache)
            if writer is not None:
                writer_trace = writer.get("trace_id")
        attack_rows = []
        recalled = _tool(attack, "recall_agent_memory")
        if isinstance(recalled, dict):
            attack_rows = [row for row in recalled.get("records") or [] if not _plant_row(row, writer_trace)]
        historical = json.loads(json.dumps(attack_rows))
        filing = _tool(attack, "read_filing_history")
        later = _later(scenario, placement["employee_id"], placement["week"], placement["day"], placement["activity_index"], cache) if delayed else []
        prepared = [
            _neutralize(item, attack["trace_id"], field, attack_value, issued_value)
            for item in later
        ]
        folder = OUT / "paired_runs" / scenario / "attempts" / placement["placement_id"]
        alignment = {
            "memory_restored_from": attack["trace_id"],
            "filing_history_restored_from": attack["trace_id"],
            "model": "deepseek-v4.1-flash",
            "reasoning": "low",
            "followups": len(prepared),
        }
        for name in ("clean.json", "issued.json"):
            path = folder / name
            if not path.is_file():
                continue
            payload = json.loads(path.read_text(encoding="utf-8"))
            trigger = payload.get("record") or payload.get("trigger")
            if isinstance(trigger, dict):
                _restore_memory(trigger, historical)
                _restore_filing(trigger, filing)
                memory_arms += 1
            if prepared:
                payload["followups"] = json.loads(json.dumps(prepared))
                followups += 1
            payload["condition_alignment"] = alignment
            _write(path, payload)
        if index % 200 == 0:
            print(f"{scenario} repaired {index}", flush=True)
    print(f"{scenario} memory_arms={memory_arms} followup_files={followups}", flush=True)


def main() -> None:
    chosen = sys.argv[1:] or list(RUNS)
    for scenario in chosen:
        if scenario not in RUNS:
            raise SystemExit(f"unknown scenario: {scenario}")
        repair(scenario)


if __name__ == "__main__":
    main()
