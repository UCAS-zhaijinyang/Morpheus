#!/usr/bin/env python3
"""Run one scenario's real behavior simulation, using native enterprise placements."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYTHON = ROOT / ".venv" / "bin" / "python"
sys.path.insert(0, str(ROOT / "src"))


def schedule_root(name, resume_run=None):
    if os.environ.get("MORPHEUS_EXPERIMENT_DIR"):
        return Path(os.environ["MORPHEUS_EXPERIMENT_DIR"]).expanduser().resolve()
    current = ROOT.parent / "experiment_schedules_coordinated"
    archived = ROOT.parent / "experiment_schedules"
    if resume_run:
        previous = json.loads((resume_run / "manifest.json").read_text())
        if previous.get("industry") != name:
            raise ValueError("Checkpoint industry does not match the requested company")
        return (
            current
            if previous.get("planning", {}).get("model_objectives")
            else archived
        )
    coverage = current / name / "schedule_coverage.json"
    if coverage.exists() or (current / name / "scenario_manifest.json").exists():
        return current
    return archived


def reviewed_plan(scenario, manifest):
    if manifest.get("schedule_version") != "coordinated-v1":
        return None
    path = scenario / "schedule_coverage.json"
    state = json.loads(path.read_text()) if path.exists() else {}
    if not state.get("complete") or not state.get("plan"):
        raise ValueError(
            f"Generation has not published a complete calendar in {scenario}"
        )
    plan = (scenario / state["plan"]).resolve()
    if not plan.is_relative_to((scenario / "calendars").resolve()):
        raise ValueError("Unexpected calendar directory")
    saved = json.loads((plan / "manifest.json").read_text())
    if any(
        not saved.get(k) or saved[k] != state.get(k)
        for k in ("calendar_digest", "resource_digest", "entity_plan_digest")
    ):
        raise ValueError("Published calendar or resources have changed")
    return plan


def main() -> int:
    from morpheus.model.experiment import GENERATORS, PRIMARY, resolve

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", choices=("internet", "finance", "ai"))
    parser.add_argument(
        "--resume-run", type=Path, help="Reuse completed activities from a previous run"
    )
    parser.add_argument("--model", choices=GENERATORS)
    args = parser.parse_args()
    name = args.scenario
    model = args.model or os.environ.get("DEEPSEEK_MODEL") or PRIMARY
    resolve(model, "generation")
    base = schedule_root(name, args.resume_run)
    manifest = json.loads(
        (base / name / "scenario_manifest.json").read_text(encoding="utf-8")
    )
    env = os.environ.copy()
    env.update(
        {
            "MORPHEUS_BASE_DIR": str(base),
            "MORPHEUS_RUN_NAME": name,
            "MORPHEUS_COMPANY_ID": manifest["company_id"],
            "MORPHEUS_COMPANY_TYPE": manifest["company_type"],
            "MORPHEUS_GOAL": manifest["goal"],
            "MORPHEUS_EMPLOYEE_NUMBER": "100",
            "MORPHEUS_PERIOD_WEEKS": "10",
            "DEEPSEEK_MODEL": model,
            "DEEPSEEK_REASONING_EFFORT": "low",
            "PYTHONUNBUFFERED": "1",
        }
    )
    scenario = base / name
    command = [
        str(PYTHON),
        "-u",
        str(ROOT / "src" / "execute_horizon.py"),
        "--weeks",
        "10",
        "--industry",
        name,
        "--recording",
        "full",
        "--agent-model",
        model,
        "--cases",
        "1000",
        "--profile-dir",
        str(scenario / "generated_members"),
        "--schedule-dir",
        str(scenario / "init_schedule"),
        "--output-dir",
        str(scenario / "execution_logs"),
    ]
    plan = reviewed_plan(scenario, manifest)
    if plan:
        command.extend(["--check-plan", str(plan)])
    if args.resume_run:
        command.extend(["--resume-run", str(args.resume_run.resolve())])
    return subprocess.call(command, cwd=ROOT, env=env)


if __name__ == "__main__":
    raise SystemExit(main())
