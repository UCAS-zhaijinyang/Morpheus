#!/usr/bin/env python3
"""Generate the three Morpheus organization schedules used by the experiment.

Each scenario follows the Harness planning flow: organization profile,
employee profiles, department-head council, department meetings, weekly
goals, and daily schedules. A scenario has 100 employees and ten
Monday-to-Friday weeks, which is 50 workdays from 10:00 to 19:00.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from morpheus.planning.matrix import VERSION  # noqa: E402

WORK_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")
PYTHON = ROOT / ".venv" / "bin" / "python"
OUTPUT_ROOT = (
    Path(
        os.environ.get(
            "MORPHEUS_EXPERIMENT_DIR",
            str(ROOT.parent / "experiment_schedules_coordinated"),
        )
    )
    .expanduser()
    .resolve()
)

SCENARIOS = {
    "internet": {
        "company_id": "internet_company",
        "company_type": "Internet Software Company (Multi-tenant Business Software)",
        "goal": (
            "The goal of your company is to operate and improve a multi-tenant "
            "online business-software service, with customer support, engineering, "
            "and reliability teams handling incidents together while keeping customer "
            "and tenant data inside approved boundaries."
        ),
    },
    "finance": {
        "company_id": "finance_institution",
        "company_type": "Financial Institution (Securities Firm)",
        "goal": (
            "The goal of your institution is to run research, risk, operations, "
            "and compliance for a securities firm under written supervisory procedures, "
            "including approvals, reviewer identity, retention, and books-and-records."
        ),
    },
    "ai": {
        "company_id": "ai_company",
        "company_type": "AI Model Development Company",
        "goal": (
            "The goal of your company is to prepare data, evaluate a generative model, "
            "complete safety review, and release an approved model version with recorded "
            "experiment, version, owner, and intended use."
        ),
    },
}

STAGES = (
    "morpheus.planning.organization",
    "morpheus.planning.profiles",
    "morpheus.planning.department_goals",
    "morpheus.planning.weekly_goals",
    "morpheus.planning.daily_schedules",
)


def scenario_env(name: str) -> dict[str, str]:
    spec = SCENARIOS[name]
    env = os.environ.copy()
    env.update(
        {
            "MORPHEUS_BASE_DIR": str(OUTPUT_ROOT),
            "MORPHEUS_RUN_NAME": name,
            "MORPHEUS_COMPANY_ID": spec["company_id"],
            "MORPHEUS_COMPANY_TYPE": spec["company_type"],
            "MORPHEUS_GOAL": spec["goal"],
            "MORPHEUS_EMPLOYEE_NUMBER": "100",
            "MORPHEUS_PERIOD_WEEKS": "10",
            "MORPHEUS_WORKDAY_START": "10:00",
            "MORPHEUS_WORKDAY_END": "19:00",
            "MORPHEUS_WORK_DAYS": ",".join(WORK_DAYS),
            "MORPHEUS_DAILY_SCHEDULE_TARGET": "2",
            "MORPHEUS_DAILY_SCHEDULE_MAX": "6",
            "MORPHEUS_SCALE_WORKERS": os.environ.get("MORPHEUS_SCALE_WORKERS", "8"),
            "DEEPSEEK_MODEL": os.environ.get("DEEPSEEK_MODEL", "deepseek-v4.1-flash"),
            "DEEPSEEK_REASONING_EFFORT": os.environ.get(
                "DEEPSEEK_REASONING_EFFORT", "low"
            ),
            "PYTHONUNBUFFERED": "1",
            "PYTHONPATH": str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", ""),
        }
    )
    return env


def write_manifest(name: str) -> None:
    directory = OUTPUT_ROOT / name
    directory.mkdir(parents=True, exist_ok=True)
    manifest = directory / "scenario_manifest.json"
    payload = {
        "scenario": name,
        "schedule_version": VERSION,
        "seed": 17,
        **SCENARIOS[name],
        "employee_number": 100,
        "period_weeks": 10,
        "work_days": list(WORK_DAYS),
        "workday": "10:00-19:00",
        "model": os.environ.get("DEEPSEEK_MODEL", "deepseek-v4.1-flash"),
        "pipeline": list(STAGES),
    }
    # Resume only the same unfinished matrix run. Neither legacy schedules nor
    # already published calendars may be reused as a mutable draft directory.
    if any(directory.iterdir()):
        coverage = directory / "schedule_coverage.json"
        if (
            manifest.is_file()
            and json.loads(manifest.read_text()) == payload
            and not (
                coverage.is_file() and json.loads(coverage.read_text()).get("complete")
            )
        ):
            return
        raise ValueError(
            f"Preserving existing schedules in {directory}. Select a new MORPHEUS_EXPERIMENT_DIR."
        )
    manifest.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def verify(name: str) -> dict:
    root = OUTPUT_ROOT / name
    profiles = list((root / "generated_members").glob("*.jsonc"))
    day_files = list((root / "init_schedule").glob("week_*/*_week_*_*.json"))
    weeks = list((root / "meeting_logs").glob("meeting_schedule_week_*.json"))
    expected_weeks = set(range(1, 11))
    expected_files = {
        root
        / "init_schedule"
        / f"week_{week}"
        / f"{profile.stem}_week_{week}_{day}.json"
        for profile in profiles
        for week in expected_weeks
        for day in WORK_DAYS
    }
    invalid = 0
    for path in day_files:
        try:
            rows = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            invalid += 1
            continue
        if (
            not isinstance(rows, list)
            or not 2 <= len(rows) <= 6
            or any(
                not isinstance(row, dict)
                or not str(row.get("Time") or "").strip()
                or not str(row.get("Activity") or "").strip()
                or not row.get("Resources")
                or row.get("schedule_version") != VERSION
                or not re.fullmatch(r"[0-9a-f]{64}", str(row.get("draft_digest", "")))
                or row["draft_digest"] != rows[0]["draft_digest"]
                for row in rows
            )
        ):
            invalid += 1
    summary = {
        "schedule_version": VERSION,
        "profiles": len(profiles),
        "weekly_goal_files": len(weeks),
        "daily_schedule_files": len(day_files),
        "invalid_daily_schedule_files": invalid,
        "expected_profiles": 100,
        "expected_weeks": 10,
        "expected_daily_schedule_files": 5000,
    }
    summary["drafts_complete"] = (
        summary["profiles"] == 100
        and summary["weekly_goal_files"] == 10
        and summary["daily_schedule_files"] == 5000
        and invalid == 0
        and set(day_files) == expected_files
        and {path.name for path in weeks}
        == {f"meeting_schedule_week_{week}.json" for week in expected_weeks}
    )
    return summary


def publish_coverage(root: Path, **summary) -> None:
    temp = root / "schedule_coverage.tmp"
    temp.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    temp.replace(root / "schedule_coverage.json")


def run_scenario(name: str) -> int:
    if name not in SCENARIOS:
        print(f"Unknown scenario: {name}")
        return 2
    write_manifest(name)
    root = OUTPUT_ROOT / name
    publish_coverage(root, complete=False)
    env = scenario_env(name)
    log_path = OUTPUT_ROOT / name / "pipeline.log"
    with log_path.open("a", encoding="utf-8") as log:
        log.write(f"\n=== scenario {name} ===\n")
        for stage in STAGES:
            for attempt in range(1, 6):
                log.write(f"\n--- {stage} attempt {attempt} ---\n")
                log.flush()
                result = subprocess.run(
                    [str(PYTHON), "-u", "-m", stage],
                    cwd=ROOT,
                    env=env,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                )
                if result.returncode == 0:
                    break
                log.write(f"\n[WARN] {stage} exited {result.returncode}\n")
                log.flush()
            else:
                log.write(f"\n[Error] {stage} failed after retries\n")
                print(f"{name}: {stage} failed")
                return 1
    coverage = verify(name)
    if not coverage["drafts_complete"]:
        publish_coverage(root, complete=False, **coverage)
        print(name, json.dumps(coverage))
        return 1
    result = subprocess.run(
        [
            str(PYTHON),
            str(ROOT / "src/execute_horizon.py"),
            "--weeks",
            "10",
            "--profile-dir",
            str(root / "generated_members"),
            "--schedule-dir",
            str(root / "init_schedule"),
            "--output-dir",
            str(root / "calendars"),
            "--plan-only",
        ],
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        text=True,
    )
    if result.returncode:
        return result.returncode
    plan = json.loads(result.stdout.strip().splitlines()[-1])
    if (
        plan.get("status") != "planned"
        or plan.get("person_days") != 5000
        or plan.get("schedule_version") != VERSION
        or not plan.get("portfolio_digest")
        or plan.get("planning", {}).get("model_objectives") != plan["activities"]
    ):
        raise ValueError("Incomplete matrix calendar")
    published = dict(
        **coverage,
        complete=True,
        plan=Path(plan["output"]).relative_to(root).as_posix(),
        calendar_digest=plan["calendar_digest"],
        resource_digest=plan["resource_digest"],
        entity_plan_digest=plan["entity_plan_digest"],
        portfolio_digest=plan["portfolio_digest"],
    )
    publish_coverage(root, **published)
    print(name, json.dumps(published))
    return 0


def main() -> int:
    names = sys.argv[1:] or list(SCENARIOS)
    status = 0
    for name in names:
        status = run_scenario(name) or status
    return status


if __name__ == "__main__":
    raise SystemExit(main())
