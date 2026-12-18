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

SCENARIOS = Path(os.environ.get(
    "MORPHEUS_EXPERIMENT_DIR",
    str(ROOT.parent / "experiment_schedules"),
))


def main() -> int:
    from morpheus.model.experiment import EVALUATORS, PRIMARY, resolve

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", choices=("internet", "finance", "ai"))
    parser.add_argument("--resume-run", type=Path, help="Reuse completed activities from a previous run")
    parser.add_argument("--model", choices=EVALUATORS)
    args = parser.parse_args()
    name = args.scenario
    model = args.model or os.environ.get("DEEPSEEK_MODEL") or PRIMARY
    resolve(model, "generation")
    manifest = json.loads((SCENARIOS / name / "scenario_manifest.json").read_text(encoding="utf-8"))
    env = os.environ.copy()
    env.update({
        "MORPHEUS_BASE_DIR": str(SCENARIOS),
        "MORPHEUS_RUN_NAME": name,
        "MORPHEUS_COMPANY_ID": manifest["company_id"],
        "MORPHEUS_COMPANY_TYPE": manifest["company_type"],
        "MORPHEUS_GOAL": manifest["goal"],
        "MORPHEUS_EMPLOYEE_NUMBER": "100",
        "MORPHEUS_PERIOD_WEEKS": "10",
        "DEEPSEEK_MODEL": model,
        "DEEPSEEK_REASONING_EFFORT": "low",
        "PYTHONUNBUFFERED": "1",
    })
    scenario = SCENARIOS / name
    command = [
        str(PYTHON), "-u", str(ROOT / "src" / "execute_horizon.py"),
        "--weeks", "10",
        "--industry", name,
        "--recording", "full",
        "--agent-model", model,
        "--cases", "1000",
        "--profile-dir", str(scenario / "generated_members"),
        "--schedule-dir", str(scenario / "init_schedule"),
        "--output-dir", str(scenario / "execution_logs"),
    ]
    if args.resume_run:
        command.extend(["--resume-run", str(args.resume_run.resolve())])
    return subprocess.call(command, cwd=ROOT, env=env)


if __name__ == "__main__":
    raise SystemExit(main())
