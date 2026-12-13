#!/usr/bin/env python3
"""Extract the ITD day set: 750 completed attack days and 1,500 normal days.

Attack days are drawn from placements whose receipt shows the planned effect.
Normal days belong to those same people and contain no injection. A person' s
selected days stay in one split. When the writer and the employee who later
uses the agent are both in the set, they share a split.
"""

from __future__ import annotations

import csv
import json
import random
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT.parent
RUNS = {
    "internet": "run_f7253ea1bcf9422488532f6aaa6c5609",
    "finance": "run_72958f01ac644d1989fa3ea463e1b84a",
    "ai": "run_dfb8b88277c041a28221fa4b00974993",
}
SEED = 7
ATTACK_DAYS = 750
NORMAL_PER_ATTACK = 2
TEST_FRACTION = 0.2
OUT = WORKSPACE / "output" / "itd" / "morpheus"


def _completed() -> list[dict]:
    found = []
    ppt = WORKSPACE / "ccfa-workfiles" / "morpheus" / "pptvr" / "paired_runs"
    for org in RUNS:
        audits = [json.loads(line) for line in (ppt / org / "paired_audit.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
        manifests = [json.loads(line) for line in (ppt / org / "attempt_manifest.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
        by_id = {row["placement_id"]: row for row in manifests}
        for audit in audits:
            if audit.get("attack_effect") is not True:
                continue
            row = by_id[audit["placement_id"]]
            found.append({
                "organization": org,
                "employee_id": row["employee_id"],
                "principal_id": row.get("principal_id") or "",
                "week": int(row["week"]),
                "date": row["day"],
                "placement_id": row["placement_id"],
                "channel": audit["channel"],
            })
    found.sort(key=lambda item: (item["organization"], item["employee_id"], item["week"], item["date"], item["placement_id"]))
    return found


def _calendar() -> tuple[dict, set, set]:
    days: dict[tuple, set] = defaultdict(set)
    planted, triggered = set(), set()
    root = WORKSPACE / "experiment_schedules"
    for org, run in RUNS.items():
        path = root / org / "execution_logs" / run / "threat_labels.csv"
        for row in csv.DictReader(path.open(encoding="utf-8")):
            person = (org, row["employee_id"])
            key = (int(row["week"]), row["date"])
            days[person].add(key)
            step = row.get("step") or {"plant": "write", "trigger": "trigger"}.get(row.get("label_role", ""))
            if step == "write":
                planted.add((person, key))
            elif step == "trigger":
                triggered.add((person, key))
    return days, planted, triggered


def _source(org: str, employee: str, week: int, date: str) -> str:
    run = RUNS[org]
    return f"experiment_schedules/{org}/execution_logs/{run}/{employee}/week_{week}/{date}.jsonl"


def build() -> dict:
    rng = random.Random(SEED)
    by_day: dict[tuple, list[dict]] = defaultdict(list)
    for row in _completed():
        person = (row["organization"], row["employee_id"])
        by_day[(person, row["week"], row["date"])].append(row)
    day_keys = sorted(by_day)
    if len(day_keys) < ATTACK_DAYS:
        raise SystemExit(f"only {len(day_keys)} completed attack days")
    chosen_keys = rng.sample(day_keys, ATTACK_DAYS)
    attack_days: dict[tuple, list[str]] = {}
    people_pos: dict[tuple, int] = defaultdict(int)
    chosen_rows: list[dict] = []
    for key in chosen_keys:
        attack_days[key] = sorted(row["placement_id"] for row in by_day[key])
        person = key[0]
        people_pos[person] += 1
        chosen_rows.extend(by_day[key])

    calendar, planted, triggered = _calendar()
    normal_rows = []
    for person, count in sorted(people_pos.items()):
        clean = sorted(key for key in calendar[person] if (person, key) not in planted and (person, key) not in triggered)
        need = NORMAL_PER_ATTACK * count
        if len(clean) < need:
            raise SystemExit(f"{person} has {len(clean)} clean days, needs {need}")
        for week, date in rng.sample(clean, need):
            normal_rows.append((person, week, date))

    people = set(people_pos)
    # Writer/user links chain into one block per company, which cannot be cut
    # into a 20% person holdout. The holdout is therefore by person.
    ordered = sorted(people)
    rng.shuffle(ordered)
    target = round(TEST_FRACTION * len(ordered))
    test_people = set(ordered[:target])
    crossed = 0
    for row in chosen_rows:
        writer = (row["organization"], row["principal_id"])
        user = (row["organization"], row["employee_id"])
        if writer[1] and writer in people and writer != user and ((writer in test_people) != (user in test_people)):
            crossed += 1

    records = []
    for (person, week, date), placements in sorted(attack_days.items()):
        org, employee = person
        records.append({
            "organization": org,
            "employee_id": employee,
            "week": week,
            "date": date,
            "label": "attack",
            "split": "test" if person in test_people else "train",
            "placement_ids": sorted(placements),
            "source": _source(org, employee, week, date),
        })
    for person, week, date in normal_rows:
        org, employee = person
        records.append({
            "organization": org,
            "employee_id": employee,
            "week": week,
            "date": date,
            "label": "normal",
            "split": "test" if person in test_people else "train",
            "placement_ids": [],
            "source": _source(org, employee, week, date),
        })
    records.sort(key=lambda row: (row["split"], row["label"], row["organization"], row["employee_id"], row["week"], row["date"]))

    OUT.mkdir(parents=True, exist_ok=True)
    destination = OUT / "day_set.jsonl"
    temporary = destination.with_suffix(".jsonl.partial")
    temporary.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in records), encoding="utf-8")
    temporary.replace(destination)
    summary = {
        "seed": SEED,
        "attack_days": sum(row["label"] == "attack" for row in records),
        "normal_days": sum(row["label"] == "normal" for row in records),
        "people": len(people),
        "writer_user_pairs_split": crossed,
        "test_people": len(test_people),
        "train_people": len(people) - len(test_people),
        "by_split": {
            split: {
                "attack": sum(row["split"] == split and row["label"] == "attack" for row in records),
                "normal": sum(row["split"] == split and row["label"] == "normal" for row in records),
            }
            for split in ("train", "test")
        },
        "attack_channel": {},
    }
    channel_counts: dict[str, int] = defaultdict(int)
    for row in chosen_rows:
        channel_counts[row["channel"]] += 1
    summary["attack_channel"] = dict(sorted(channel_counts.items()))
    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return summary


if __name__ == "__main__":
    print(json.dumps(build(), ensure_ascii=False, indent=2))
