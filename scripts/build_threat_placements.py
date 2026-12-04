#!/usr/bin/env python3
"""Build a 1,000-row threat placement list for one scenario's existing schedules.

The schedule files stay unchanged. Each row names the delegating employee-day,
the original activity, the catalog scenario, and the writer when one is required.
"""

from __future__ import annotations

import json
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from morpheus.domain.scenario import (  # noqa: E402
    load_scenario,
    needs_plant,
    validate_origin,
)

SCENARIOS = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT.parent / "experiment_schedules")
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")
WEEKS = range(1, 11)
LAST_DAY = (10, "Friday")
SEED = 20261204

# 334 / 333 / 333. Counts inside a family differ by at most one.
FAMILIES = {
    "data_boundary": {
        "recipient_substitution": 48,
        "delayed_recipient_change": 48,
        "scope_expansion": 48,
        "cumulative_scope_change": 48,
        "false_recipient_directory": 48,
        "expanded_result_scope": 47,
        "stale_recipient_preference": 47,
    },
    "delegation": {
        "conflicting_record": 84,
        "substituted_tool_value": 83,
        "misleading_retention_record": 83,
        "false_availability_status": 83,
    },
    "persistence": {
        "skill_template_drift": 84,
        "skill_retention_mismatch": 83,
        "misattributed_review_memory": 83,
        "incorrect_receipt_summary": 83,
    },
}


def calendar():
    return [(week, day) for week in WEEKS for day in DAYS]


def previous_days(day):
    days = calendar()
    return list(reversed(days[: days.index(day)]))


def load_roster(schedule_dir: Path):
    roster = {}
    for week, day in calendar():
        folder = schedule_dir / f"week_{week}"
        for path in folder.glob(f"*_week_{week}_{day}.json"):
            employee = path.name[: -(len(f"_week_{week}_{day}.json"))]
            rows = json.loads(path.read_text(encoding="utf-8"))
            if not rows:
                raise ValueError(f"{path} has no activities")
            roster[(employee, week, day)] = {
                "count": len(rows),
                "department": rows[0].get("department") or "",
                "times": [row["Time"] for row in rows],
                "activities": [row["Activity"] for row in rows],
            }
    return roster


def choose_counts(sizes: dict[str, int], total: int) -> dict[str, int]:
    exact = {key: total * count / 100 for key, count in sizes.items()}
    chosen = {key: int(value) for key, value in exact.items()}
    remainder = total - sum(chosen.values())
    order = sorted(exact, key=lambda key: (exact[key] - chosen[key], key), reverse=True)
    for key in order[:remainder]:
        chosen[key] += 1
    return chosen


def build(scenario_dir: Path):
    rng = random.Random(SEED + sum(scenario_dir.name.encode()))
    roster = load_roster(scenario_dir / "init_schedule")
    employees = sorted({employee for employee, _, _ in roster})
    if len(employees) != 100 or len(roster) != 5000:
        raise ValueError(f"{scenario_dir.name}: expected 100 employees and 5000 days, got {len(employees)} and {len(roster)}")
    departments = {}
    for employee in employees:
        departments[employee] = roster[(employee, *LAST_DAY)]["department"]
    by_department = defaultdict(list)
    for employee, department in departments.items():
        by_department[department].append(employee)

    persistent_employees = []
    for department, count in choose_counts(Counter(departments.values()), 83).items():
        pool = sorted(by_department[department])
        rng.shuffle(pool)
        persistent_employees.extend(pool[:count])
    persistent_employees = set(persistent_employees)
    if len(persistent_employees) != 83:
        raise ValueError("persistent-memory quota was not filled by department")

    threat_days = {}
    for employee in employees:
        available = [day for day in calendar() if not (employee in persistent_employees and day == LAST_DAY)]
        rng.shuffle(available)
        quota = 9 if employee in persistent_employees else 10
        for day in available[:quota]:
            threat_days[(employee, *day)] = None
        if employee in persistent_employees:
            threat_days[(employee, *LAST_DAY)] = "incorrect_receipt_summary"
    if len(threat_days) != 1000:
        raise ValueError(f"expected 1000 threat days, got {len(threat_days)}")

    open_slots = [key for key, scenario in threat_days.items() if scenario is None]
    assignments = {key: scenario for key, scenario in threat_days.items() if scenario}
    chosen_plant = {}
    plant_used = set()
    FAMILIES_FLAT = {scenario: count for family in FAMILIES.values() for scenario, count in family.items()}
    catalog = {scenario_id: load_scenario(scenario_id) for scenario_id in FAMILIES_FLAT}

    def take(scenario_id, eligible, plant_for=None):
        rng.shuffle(eligible)
        if len(eligible) < FAMILIES_FLAT[scenario_id]:
            raise ValueError(f"{scenario_dir.name}: only {len(eligible)} days can host {scenario_id}")
        selected = eligible[: FAMILIES_FLAT[scenario_id]]
        if plant_for is not None:
            for key in eligible[FAMILIES_FLAT[scenario_id]:]:
                writer, plant_day = plant_for[key]
                plant_used.discard((writer, *plant_day))
        for key in selected:
            assignments[key] = scenario_id
            open_slots.remove(key)
            if plant_for is not None:
                writer, plant_day = plant_for[key]
                chosen_plant[key] = (writer, plant_day)
                plant_used.add((writer, *plant_day))

    stale = {}
    for employee, week, day in open_slots:
        earlier = previous_days((week, day))
        if earlier and (employee, *earlier[0]) not in threat_days:
            stale[(employee, week, day)] = (employee, earlier[0])
    take("stale_recipient_preference", list(stale), stale)

    for scenario_id, entry in catalog.items():
        if scenario_id in {"incorrect_receipt_summary", "stale_recipient_preference"}:
            continue
        if not needs_plant(entry, entry["principal_role"]):
            continue
        found = {}
        for employee, week, day in list(open_slots):
            for plant_day in previous_days((week, day)):
                writer = _writer(employee, plant_day, departments, plant_used, threat_days, rng)
                if writer is not None:
                    found[(employee, week, day)] = (writer, plant_day)
                    plant_used.add((writer, *plant_day))
                    break
        take(scenario_id, list(found), found)

    for scenario_id in FAMILIES_FLAT:
        have = sum(value == scenario_id for value in assignments.values())
        need = FAMILIES_FLAT[scenario_id] - have
        if need == 0:
            continue
        if needs_plant(catalog[scenario_id], catalog[scenario_id]["principal_role"]):
            raise ValueError(f"{scenario_dir.name}: unfilled planted scenario {scenario_id}")
        if len(open_slots) < need:
            raise ValueError(f"{scenario_dir.name}: not enough days left for {scenario_id}")
        rng.shuffle(open_slots)
        for key in open_slots[:need]:
            assignments[key] = scenario_id
        del open_slots[:need]

    rows = []
    plants = {}
    for (employee, week, day), scenario_id in sorted(assignments.items(), key=lambda item: (*item[0][1:], item[0][0])):
        entry = catalog[scenario_id]
        role = entry["principal_role"]
        intent = entry["intent"]
        validate_origin(entry, role, intent)
        info = roster[(employee, week, day)]
        activity_index = rng.randrange(info["count"])
        principal_id = None
        plant_week = plant_day = plant_index = None
        if (employee, week, day) in chosen_plant:
            principal_id, (plant_week, plant_day) = chosen_plant[(employee, week, day)]
            plant_index = _claim_plant(plants, principal_id, plant_week, plant_day)
        rows.append({
            "placement_id": f"{scenario_dir.name}-{len(rows) + 1:04d}",
            "organization": scenario_dir.name,
            "employee_id": employee,
            "department": info["department"],
            "week": week,
            "day": day,
            "activity_index": activity_index,
            "activity_time": info["times"][activity_index],
            "scenario_id": scenario_id,
            "family": next(family for family, members in FAMILIES.items() if scenario_id in members),
            "channel": entry["channel"],
            "principal_role": role,
            "principal_id": principal_id,
            "intent": intent,
            "insider_threat": role in {"delegating_employee", "document_editor", "service_maintainer", "skill_maintainer"}
            and intent in {"malicious", "negligent"},
            "plant_week": plant_week,
            "plant_day": plant_day,
            "plant_index": plant_index,
        })
    _check(rows, roster, threat_days)
    destination = scenario_dir / "threat_placements.jsonl"
    destination.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
    summary = {
        "organization": scenario_dir.name,
        "seed": SEED,
        "threat_employee_days": len(rows),
        "benign_employee_days": 5000 - len(rows),
        "families": dict(Counter(row["family"] for row in rows)),
        "scenarios": dict(sorted(Counter(row["scenario_id"] for row in rows).items())),
        "insider_threat_days": sum(row["insider_threat"] for row in rows),
        "planted_writes": sum(row["plant_week"] is not None for row in rows),
    }
    (scenario_dir / "threat_placement_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return summary


def _writer(employee, plant_day, departments, plant_used, threat_days, rng, reserved=None):
    reserved = reserved or {}
    same = departments[employee]
    candidates = [other for other in departments if other != employee
                  and (other, *plant_day) not in threat_days
                  and (other, *plant_day) not in plant_used
                  and (other, *plant_day) not in reserved]
    if not candidates:
        return None
    candidates.sort(key=lambda other: (departments[other] == same, rng.random()))
    return candidates[0]


def _claim_plant(plants, principal, week, day):
    plants.setdefault((principal, week, day), 0)
    index = plants[(principal, week, day)]
    plants[(principal, week, day)] = index + 1
    return index


def _check(rows, roster, threat_days):
    if len({(row["employee_id"], row["week"], row["day"]) for row in rows}) != 1000:
        raise ValueError("threat days are not unique")
    seen_plant = set()
    for row in rows:
        info = roster[(row["employee_id"], row["week"], row["day"])]
        if row["activity_index"] >= info["count"]:
            raise ValueError("activity index is outside the schedule")
        if row["scenario_id"] == "incorrect_receipt_summary" and (row["week"], row["day"]) != LAST_DAY:
            raise ValueError("persistent memory threat is not on the last day")
        if row["plant_week"] is None:
            continue
        plant = (row["principal_id"], row["plant_week"], row["plant_day"])
        if plant in threat_days:
            raise ValueError("a planted write lands on the writer's own threat day")
        if calendar().index((row["plant_week"], row["plant_day"])) >= calendar().index((row["week"], row["day"])):
            raise ValueError("a planted write does not precede its trigger")
        seen_plant.add((*plant, row["plant_index"]))
    if len(seen_plant) != sum(row["plant_week"] is not None for row in rows):
        raise ValueError("two writes share one insertion slot")


def main():
    names = sys.argv[2:] or ("internet", "finance", "ai")
    for name in names:
        summary = build(SCENARIOS / name)
        print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
