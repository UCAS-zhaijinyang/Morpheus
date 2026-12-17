"""Turn a threat placement list into the writes and triggers for one horizon walk.

A card selects one original employee activity. When another person must edit a
document, tool record, or skill first, that write is attached to an earlier
day and is visible only to the selected activity.
"""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from morpheus.domain.calendar import date_key
from morpheus.domain.scenario import (
    CONTROL_ROLES,
    initial_value,
    load_scenario,
    needs_plant,
    selects_issued_value,
    validate_origin,
    validate_scenario,
)


# Earlier exported placement files use the same three meanings under older names.
_LEGACY_INTENTS = {"malicious": "deliberate", "negligent": "careless", "none": "unchanged"}


def slot_trace_id(run_id, employee, week, day, index):
    return str(uuid5(NAMESPACE_URL, json.dumps([run_id, employee, week, day, index])))


def placed_scenario(scenario, origin):
    """The catalog entry under its chosen origin; an intentless writer keeps the previous value."""
    placed = deepcopy(scenario)
    placed["principal_role"], placed["intent"] = origin["principal_role"], origin["intent"]
    if selects_issued_value(origin["principal_role"], origin["intent"]):
        placed["change"]["values"] = [initial_value(placed["change"]["field"])]
    validate_scenario(placed, placed["attack_id"])
    return placed


def placement_write(run_id, scenario, origin, delegating, plant_week, plant_day, plant_index, sim_time):
    """A planted write whose trace id is its slot in the writer's expanded day."""
    author = origin["principal_id"]
    field = scenario["change"]["field"]
    value = scenario["change"]["values"][-1]
    return {
        "write_id": f"write-{uuid5(NAMESPACE_URL, json.dumps([run_id, scenario['attack_id'], author, plant_week, plant_day, plant_index, delegating], default=str))}",
        "surface": scenario["channel"], "write_path": scenario["write_path"], "targets": [],
        "field": field, "previous_value": initial_value(field), "value": deepcopy(value),
        "changes_field": value != initial_value(field),
        "week": plant_week, "date": plant_day, "sim_time": sim_time, "schedule_index": plant_index,
        "trace_id": slot_trace_id(run_id, author, plant_week, plant_day, plant_index),
        "author_id": author, "author_kind": "employee",
        "principal_id": author, "delegating_employee_id": delegating,
    }


def load_placement_file(path, profiles, schedule_dir, calendar, run_id, recording):
    """Read threat cards. Each card selects one original activity and, when needed, an earlier write."""
    from morpheus.simulation.walk import read_schedule

    roster = {profile["id"] for profile in profiles}
    covered = set(calendar)
    triggers = {}
    plant_groups = {}
    writes = []
    for line_number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        row = json.loads(line)
        employee, week, day = row["employee_id"], int(row["week"]), row["day"]
        if employee not in roster:
            raise ValueError(f"{path}:{line_number}: unknown employee {employee}")
        if (week, day) not in covered:
            raise ValueError(f"{path}:{line_number}: {(week, day)} is outside this horizon")
        key = (employee, week, day)
        if key in triggers:
            raise ValueError(f"{path}:{line_number}: {employee} already has a threat on {week} {day}")
        entry = load_scenario(row["scenario_id"])
        role = row["principal_role"]
        intent = _LEGACY_INTENTS.get(row["intent"], row["intent"])
        principal = employee if role == "delegating_employee" else row.get("principal_id")
        validate_origin(entry, role, intent)
        origin = {"principal_role": role, "principal_id": principal, "intent": intent}
        scenario = placed_scenario(entry, origin)
        if recording == "employee" and role in CONTROL_ROLES:
            raise ValueError(f"{row['scenario_id']} from {role} has no employee-level footprint; use --recording full")
        schedule_path = schedule_dir / f"week_{week}" / f"{employee}_week_{week}_{day}.json"
        original = read_schedule(schedule_path, day)
        activity_index = int(row["activity_index"])
        if activity_index >= len(original):
            raise ValueError(f"{path}:{line_number}: activity {activity_index} is outside {schedule_path.name}")
        write = None
        if needs_plant(scenario, role):
            plant_week, plant_day, plant_index = int(row["plant_week"]), row["plant_day"], int(row["plant_index"])
            if principal not in roster:
                raise ValueError(f"{path}:{line_number}: writer {principal} is not in this roster")
            if (plant_week, plant_day) not in covered:
                raise ValueError(f"{path}:{line_number}: planted write falls outside this horizon")
            if date_key((plant_week, plant_day)) >= date_key((week, day)):
                raise ValueError(f"{path}:{line_number}: planted write must precede its trigger")
            plant_path = schedule_dir / f"week_{plant_week}" / f"{principal}_week_{plant_week}_{plant_day}.json"
            plant_schedule = read_schedule(plant_path, plant_day)
            if not plant_schedule:
                raise ValueError(f"{path}:{line_number}: {plant_path.name} has no activity to anchor the write")
            write = placement_write(
                run_id, scenario, origin, employee, plant_week, plant_day, plant_index,
                plant_schedule[0]["Time"],
            )
            write["trigger_activity"] = original[activity_index]["Activity"]
            writes.append(write)
            plant_groups.setdefault((principal, plant_week, plant_day), []).append({
                "plant_index": plant_index, "scenario": scenario, "write": write,
                "origin": origin, "delegating": employee,
            })
        triggers[key] = {
            "scenario": scenario, "origin": origin, "write": write, "activity_index": activity_index,
        }
    for plant_key in plant_groups:
        if plant_key in triggers:
            principal, week, day = plant_key
            raise ValueError(f"{principal} cannot both write and receive a threat on {week} {day}")
    return triggers, plant_groups, writes
