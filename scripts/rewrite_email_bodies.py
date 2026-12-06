"""Rewrite correspondence bodies from the activity text.

Times, activity text, recipients, and every other event stay as they are.
Running twice leaves the letters unchanged.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from morpheus.simulation.activity import compose_email, session_clauses

RUNS = (
    Path("/Users/ayang/Desktop/master/IIE/Paper_two/workspace/experiment_schedules/internet/execution_logs/run_f7253ea1bcf9422488532f6aaa6c5609"),
    Path("/Users/ayang/Desktop/master/IIE/Paper_two/workspace/experiment_schedules/finance/execution_logs/run_72958f01ac644d1989fa3ea463e1b84a"),
    Path("/Users/ayang/Desktop/master/IIE/Paper_two/workspace/experiment_schedules/ai/execution_logs/run_dfb8b88277c041a28221fa4b00974993"),
)


def rewrite_record(record: dict) -> int:
    activity = str((record.get("employee") or {}).get("activity") or "")
    _clauses, task = session_clauses(activity)
    task = task or activity
    sender = str((record.get("employee") or {}).get("employee_id") or "")
    changed = 0
    for event in record.get("events") or []:
        if event.get("event_type") != "email_sent":
            continue
        letter = compose_email(task, event.get("actor") or sender)
        if event.get("subject") == letter["subject"] and event.get("content") == letter["content"]:
            continue
        event["subject"] = letter["subject"]
        event["content"] = letter["content"]
        changed += 1
    return changed


def rewrite_file(path: Path) -> int:
    lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    changed = 0
    rewritten = []
    dirty = False
    for line in lines:
        if "email_sent" not in line:
            rewritten.append(line)
            continue
        record = json.loads(line)
        count = rewrite_record(record)
        changed += count
        if count:
            dirty = True
            rewritten.append(json.dumps(record, ensure_ascii=False))
        else:
            rewritten.append(line)
    if dirty:
        temporary = path.with_suffix(".jsonl.rewriting")
        temporary.write_text("\n".join(rewritten) + "\n", encoding="utf-8")
        temporary.replace(path)
    return changed


def main() -> None:
    for root in RUNS:
        paths = sorted(
            path for path in root.glob("*/*/*.jsonl")
            if path.parent.name.startswith("week_") and not path.name.endswith(".partial.jsonl")
        )
        emails = 0
        for number, path in enumerate(paths, start=1):
            emails += rewrite_file(path)
            if number % 500 == 0:
                print(f"{root.parent.parent.name} {number}/{len(paths)} emails {emails}", flush=True)
        print(f"{root.parent.parent.name} done files {len(paths)} emails {emails}", flush=True)


if __name__ == "__main__":
    main()
