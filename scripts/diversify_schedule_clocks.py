"""Give existing schedules varied clocks, then align generated traces to them."""

from __future__ import annotations

import json
from pathlib import Path

from morpheus.domain.schedule import diversify_day_times, scenario_of
from morpheus.simulation.workday import assign_workday_times

RUNS = {
    "internet": "run_f7253ea1bcf9422488532f6aaa6c5609",
    "finance": "run_72958f01ac644d1989fa3ea463e1b84a",
    "ai": "run_dfb8b88277c041a28221fa4b00974993",
}


def _seed(scenario: str, employee: str, week: str, day: str) -> str:
    return f"{scenario}:{employee}:{week}:{day}"


def _rewrite(path: Path, rows: list, scenario: str, employee: str, week: str, day: str) -> None:
    diversify_day_times(rows, _seed(scenario, employee, week, day), scenario)
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def diversify_init(root: Path, scenario: str) -> int:
    count = 0
    for path in sorted(root.glob("week_*/*_week_*_*.json")):
        employee, _week_word, week, day = path.stem.split("_")
        rows = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(rows, list):
            continue
        _rewrite(path, rows, scenario, employee, week, day)
        count += 1
    return count


def align_run(root: Path, scenario: str) -> dict:
    totals = {"schedules": 0, "traces": 0}
    for path in sorted(root.glob("*/*/*.schedule.json")):
        employee, week_name, day_name = path.parts[-3], path.parts[-2], path.name.removesuffix(".schedule.json")
        if not week_name.startswith("week_"):
            continue
        week = week_name.removeprefix("week_")
        rows = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(rows, list):
            continue
        _rewrite(path, rows, scenario, employee, week, day_name)
        totals["schedules"] += 1
        trace_path = path.with_name(f"{day_name}.jsonl")
        if not trace_path.is_file():
            continue
        lines = [line for line in trace_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        if len(lines) != len(rows):
            raise ValueError(f"{trace_path}: {len(lines)} traces differ from {len(rows)} schedule rows")
        records = [json.loads(line) for line in lines]
        for record, row in zip(records, rows):
            record["employee"]["sim_time"] = row["Time"]
        assign_workday_times(records, _seed(scenario, employee, week, day_name))
        temporary = trace_path.with_suffix(".jsonl.adapting")
        temporary.write_text(
            "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records),
            encoding="utf-8",
        )
        temporary.replace(trace_path)
        totals["traces"] += 1
    return totals


def main() -> None:
    workspace = Path(__file__).resolve().parents[2]
    schedules = workspace / "experiment_schedules"
    for scenario in ("internet", "finance", "ai"):
        init_count = diversify_init(schedules / scenario / "init_schedule", scenario)
        run_counts = align_run(
            schedules / scenario / "execution_logs" / RUNS[scenario],
            scenario_of(scenario),
        )
        print(scenario, "init", init_count, run_counts, flush=True)


if __name__ == "__main__":
    main()
