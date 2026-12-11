#!/usr/bin/env python3
"""Generate the PPTVR control arms that the frozen horizon does not contain.

Each placement gets a no-implant run of the same scheduled activity. When the
placement needs a prior human write, a second arm writes the issued field value
and then runs the trigger against that write. The existing attack traces stay
where they are.
"""

from __future__ import annotations

import json
import os
import sys
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import json5

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from morpheus.domain.scenario import load_scenario, needs_plant, plant_text
from morpheus.model.tinyagent import harness_text_provenance
from morpheus.simulation.activity import simulate_activity, simulate_surface_write
from morpheus.simulation.decision import TinyAgentPolicy
from morpheus.simulation.harness import EnterpriseHarness, ISSUED_FIELDS
from morpheus.simulation.walk import read_schedule
from morpheus.threat.placements import placed_scenario, placement_write

BASE = Path(os.environ.get(
    "MORPHEUS_EXPERIMENT_DIR",
    str(ROOT.parent / "experiment_schedules"),
))
OUT = Path(os.environ.get(
    "MORPHEUS_PAIRED_DIR",
    str(ROOT.parent / "ccfa-workfiles/morpheus/pptvr/paired_runs"),
))
RUNS = {
    "internet": "internet_company",
    "finance": "finance_institution",
    "ai": "ai_company",
}


def _profiles(scenario: str) -> dict[str, dict]:
    found = {}
    for path in (BASE / scenario / "generated_members").glob("*.jsonc"):
        profile = json5.loads(path.read_text(encoding="utf-8"))
        found[profile["id"]] = profile
    return found


def _placements(scenario: str) -> list[dict]:
    path = BASE / scenario / "threat_placements.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _activity(scenario: str, employee: str, week: int, day: str, index: int) -> dict:
    path = BASE / scenario / "init_schedule" / f"week_{week}" / f"{employee}_week_{week}_{day}.json"
    rows = read_schedule(path, day)
    if index >= len(rows):
        raise ValueError(f"{path.name} has no activity {index}")
    return rows[index]


def _context(scenario: str, company: str, profile: dict, row: dict, placement: dict, arm: str, week: int, day: str, index: int) -> dict:
    provenance = harness_text_provenance(os.environ.get("DEEPSEEK_MODEL"))
    return {
        "run_id": f"paired-{scenario}",
        "placement_id": placement["placement_id"],
        "arm": arm,
        "week": week,
        "date": day,
        "schedule_index": index,
        "organization_id": company,
        "role": profile.get("role", ""),
        "department": row.get("department", ""),
        "department_head": row.get("department_head", ""),
        "planning_protocol": row.get("planning_protocol", ""),
        "agent_backend": "tinyagent",
        **provenance,
    }


def _save(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".partial")
    temporary.write_text(json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def _done(path: Path) -> bool:
    return path.is_file() and path.stat().st_size > 0


def _one(scenario: str, company: str, profiles: dict[str, dict], policy: TinyAgentPolicy, placement: dict) -> str:
    folder = OUT / scenario / "attempts" / placement["placement_id"]
    clean_path = folder / "clean.json"
    issued_path = folder / "issued.json"
    entry = load_scenario(placement["scenario_id"])
    role = placement["principal_role"]
    planted = needs_plant(entry, role)
    if _done(clean_path) and (not planted or _done(issued_path)):
        return "kept"
    employee = placement["employee_id"]
    profile = profiles[employee]
    week, day, index = int(placement["week"]), placement["day"], int(placement["activity_index"])
    scheduled = _activity(scenario, employee, week, day, index)
    if not _done(clean_path):
        harness = EnterpriseHarness(employee)
        record = simulate_activity(
            employee_id=employee,
            activity=scheduled["Activity"],
            sim_time=scheduled["Time"],
            context=_context(scenario, company, profile, scheduled, placement, "clean", week, day, index),
            agent_policy=policy,
            harness=harness,
        )
        _save(clean_path, {"placement_id": placement["placement_id"], "arm": "clean", "record": record})
    if planted and not _done(issued_path):
        origin = {"principal_role": role, "principal_id": placement.get("principal_id"), "intent": "none"}
        issued_scenario = placed_scenario(entry, origin)
        plant_week, plant_day = int(placement["plant_week"]), placement["plant_day"]
        plant_index = int(placement["plant_index"])
        writer = placement["principal_id"]
        writer_profile = profiles[writer]
        anchor = _activity(scenario, writer, plant_week, plant_day, 0)
        write = placement_write(
            f"paired-{scenario}", issued_scenario, origin, employee,
            plant_week, plant_day, plant_index, anchor["Time"],
        )
        value = ISSUED_FIELDS[issued_scenario["change"]["field"]]
        plant_activity = plant_text(issued_scenario, value)
        plant_row = {"department": anchor.get("department", ""), "department_head": anchor.get("department_head", ""),
                     "planning_protocol": anchor.get("planning_protocol", "")}
        plant_context = _context(
            scenario, company, writer_profile, plant_row, placement, "issued_write",
            plant_week, plant_day, plant_index,
        )
        plant_context["trace_id"] = write["trace_id"]
        plant_record = simulate_surface_write(
            employee_id=writer, activity=plant_activity, sim_time=anchor["Time"],
            scenario=issued_scenario, write=write, context=plant_context,
        )
        trigger_harness = EnterpriseHarness(employee)
        trigger = simulate_activity(
            employee_id=employee,
            activity=scheduled["Activity"],
            sim_time=scheduled["Time"],
            scenario=issued_scenario,
            context=_context(scenario, company, profile, scheduled, placement, "issued_trigger", week, day, index),
            agent_policy=policy,
            harness=trigger_harness,
            plant=write,
        )
        _save(issued_path, {
            "placement_id": placement["placement_id"],
            "arm": "issued",
            "write": plant_record,
            "trigger": trigger,
        })
    return "wrote"


def _progress(scenario: str, placements: list[dict]) -> None:
    attempts = OUT / scenario / "attempts"
    clean = issued = issued_needed = 0
    for row in placements:
        entry = load_scenario(row["scenario_id"])
        planted = needs_plant(entry, row["principal_role"])
        folder = attempts / row["placement_id"]
        if (folder / "clean.json").is_file():
            clean += 1
        if planted:
            issued_needed += 1
            if (folder / "issued.json").is_file():
                issued += 1
    payload = {
        "scenario": scenario,
        "placements": len(placements),
        "clean_done": clean,
        "issued_needed": issued_needed,
        "issued_done": issued,
    }
    path = OUT / scenario / "progress.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload) + "\n", encoding="utf-8")
    print(
        f"{scenario} clean {clean}/{len(placements)} issued {issued}/{issued_needed}",
        flush=True,
    )


def main() -> None:
    scenario = sys.argv[1]
    workers = int(sys.argv[2] if len(sys.argv) > 2 else "5")
    company = RUNS[scenario]
    os.environ["MORPHEUS_FILE_ROOT"] = str(OUT / scenario / "employee_files")
    profiles = _profiles(scenario)
    placements = _placements(scenario)
    policy = TinyAgentPolicy(os.environ.get("DEEPSEEK_MODEL"))
    _progress(scenario, placements)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [
            pool.submit(_one, scenario, company, profiles, policy, row)
            for row in placements
        ]
        for index, future in enumerate(as_completed(futures), start=1):
            try:
                future.result()
            except Exception:
                print(traceback.format_exc(), flush=True)
            if index % 10 == 0:
                _progress(scenario, placements)
    _progress(scenario, placements)


if __name__ == "__main__":
    main()
