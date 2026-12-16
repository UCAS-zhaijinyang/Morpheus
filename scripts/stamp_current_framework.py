#!/usr/bin/env python3
"""Stamp already generated activities with the current entity labels.

The model trace is kept. Each event gains the entity, trace, and state fields
the recorder now writes, and each write or trigger gains the seven-field day
label. Nothing is sent to a model.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from morpheus.domain.labels import activity_label
from morpheus.simulation.activity import _event_entity

RUNS = (
    Path(__file__).resolve().parents[2] / "experiment_schedules/internet/execution_logs/run_f7253ea1bcf9422488532f6aaa6c5609",
    Path(__file__).resolve().parents[2] / "experiment_schedules/finance/execution_logs/run_72958f01ac644d1989fa3ea463e1b84a",
    Path(__file__).resolve().parents[2] / "experiment_schedules/ai/execution_logs/run_dfb8b88277c041a28221fa4b00974993",
)
INTENTS = {
    "malicious": "deliberate", "negligent": "careless", "none": "unchanged",
    "deliberate": "deliberate", "careless": "careless", "unchanged": "unchanged",
}


def _records(text: str) -> list[dict]:
    rows = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            rows = []
            break
    else:
        return rows
    decoder = json.JSONDecoder()
    index = 0
    found = []
    while index < len(text):
        while index < len(text) and text[index].isspace():
            index += 1
        if index >= len(text):
            break
        try:
            obj, end = decoder.raw_decode(text, index)
        except json.JSONDecodeError:
            break
        if isinstance(obj, dict) and obj.get("trace_id"):
            found.append(obj)
        index = end
    return found


def _label(record: dict) -> None:
    scenario = record.get("scenario")
    if not isinstance(scenario, dict) or not scenario.get("channel"):
        return
    if scenario.get("intent") in INTENTS:
        scenario["intent"] = INTENTS[scenario["intent"]]
    employee = record["employee"]["employee_id"]
    delegating = scenario.get("delegating_employee_id") or employee
    step = "write" if scenario.get("label_role") == "plant" or record.get("execution_mode") == "employee_direct" else "trigger"
    scenario.update(activity_label(scenario, step, delegating, outcome=scenario.get("outcome")))
    if step == "trigger":
        scenario["result"] = "completed" if scenario.get("outcome") == "executed" else "incomplete"


def _stamp(record: dict) -> int:
    _label(record)
    context = dict(record.get("context") or {})
    context.setdefault("trace_id", record.get("trace_id"))
    employee_id = (record.get("employee") or {}).get("employee_id")
    context.setdefault("employee_id", employee_id)
    scenario = record.get("scenario") or {}
    if scenario.get("attack_id"):
        context.setdefault("scenario_id", scenario["attack_id"])
    if employee_id:
        context.setdefault("agent_id", f"{employee_id}/simulated-agent")
    stamped = 0
    for event in record.get("events") or []:
        if event.get("entity_id"):
            continue
        event.update(_event_entity(
            event.get("event_type"), event.get("event_id"), event.get("actor"),
            event, event.get("parent_event_id"), context,
        ))
        stamped += 1
    return stamped


def stamp_run(root: Path) -> None:
    paths = sorted(
        path for path in root.glob("*/*/*.jsonl")
        if path.parent.name.startswith("week_") and ".partial" not in path.name and ".adapting" not in path.name
    )
    files = events = 0
    for number, path in enumerate(paths, start=1):
        records = _records(path.read_text(encoding="utf-8"))
        if not records:
            raise SystemExit(f"{path}: no activities")
        count = sum(_stamp(record) for record in records)
        if count:
            temporary = path.with_suffix(".jsonl.stamping")
            temporary.write_text("".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records), encoding="utf-8")
            temporary.replace(path)
            files += 1
            events += count
        if number % 500 == 0:
            print(f"{root.parent.parent.name} {number}/{len(paths)}", flush=True)
    print(f"{root.parent.parent.name} stamped files={files} events={events} days={len(paths)}", flush=True)


def main() -> None:
    for run in RUNS:
        stamp_run(run)


if __name__ == "__main__":
    main()
