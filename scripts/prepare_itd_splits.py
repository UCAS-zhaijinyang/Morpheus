#!/usr/bin/env python3
"""Freeze the ITD employee splits for CERT r4.2 and the Morpheus mixed day set.

CERT uses the existing 5,000-day slice. Employees are divided 60/20/20, and
the 70 answer-key actors are divided the same way so every partition contains
positive people. Morpheus keeps the frozen test people and holds out one
quarter of the remaining people for validation.
"""

from __future__ import annotations

import csv
import hashlib
import json
import random
from collections import defaultdict
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parents[2]
CERT_FEATURES = WORKSPACE / "output" / "cert-r4.2" / "detection" / "svm_features.csv"
CERT_OUT = WORKSPACE / "output" / "cert-r4.2" / "detection"
MORPHEUS_DAYS = WORKSPACE / "output" / "itd" / "morpheus" / "day_set.jsonl"
MORPHEUS_SUMMARY = WORKSPACE / "output" / "itd" / "morpheus" / "summary.json"
CERT_SEED = "CERT-r4.2-itd-20261211"
MORPHEUS_VAL_SEED = 11


def _parts(items: list, rng: random.Random) -> dict[str, list]:
    ordered = list(items)
    rng.shuffle(ordered)
    n = len(ordered)
    n_train = n * 60 // 100
    n_val = n * 20 // 100
    return {
        "train": ordered[:n_train],
        "val": ordered[n_train:n_train + n_val],
        "test": ordered[n_train + n_val:],
    }


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".partial")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)


def prepare_cert() -> dict:
    by_user: dict[str, list[dict]] = defaultdict(list)
    with CERT_FEATURES.open(encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            by_user[row["user"]].append(row)
    actors = sorted(user for user, rows in by_user.items() if any(row["label"] == "1" for row in rows))
    others = sorted(user for user in by_user if user not in set(actors))
    rng = random.Random(CERT_SEED)
    assignment = {}
    for group in (actors, others):
        for split, users in _parts(group, rng).items():
            for user in users:
                assignment[user] = split
    lines = []
    counts = {split: {"people": 0, "attack": 0, "normal": 0, "actors": 0} for split in ("train", "val", "test")}
    for user in sorted(assignment):
        split = assignment[user]
        counts[split]["people"] += 1
        if user in set(actors):
            counts[split]["actors"] += 1
        for row in sorted(by_user[user], key=lambda item: item["date"]):
            label = "attack" if row["label"] == "1" else "normal"
            counts[split][label] += 1
            person_hash = hashlib.sha256(("CERT:r4.2:person:" + user).encode()).hexdigest()
            lines.append(json.dumps({
                "dataset": "cert-r4.2",
                "user": user,
                "date": row["date"],
                "label": label,
                "split": split,
                "person_id_hash": person_hash,
            }, ensure_ascii=False))
    destination = CERT_OUT / "itd_employee_split.jsonl"
    _write(destination, "\n".join(lines) + "\n")
    summary = {
        "dataset": "cert-r4.2",
        "seed": CERT_SEED,
        "rule": "Split employees 60/20/20. Actors and other employees are shuffled separately so train, val, and test each contain actors. Every day of an employee follows that employee.",
        "source_days": str(CERT_FEATURES.relative_to(WORKSPACE)),
        "events": "output/cert-r4.2/metrics/person_day_input.csv joined on person_id_hash",
        "counts": counts,
        "sha256": hashlib.sha256(destination.read_bytes()).hexdigest(),
    }
    _write(CERT_OUT / "itd_employee_split_summary.json", json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    return summary


def prepare_morpheus() -> dict:
    rows = [json.loads(line) for line in MORPHEUS_DAYS.read_text(encoding="utf-8").splitlines() if line.strip()]
    train_people = sorted({(row["organization"], row["employee_id"]) for row in rows if row["split"] == "train"})
    rng = random.Random(MORPHEUS_VAL_SEED)
    rng.shuffle(train_people)
    n_val = len(train_people) // 4
    val_people = set(train_people[:n_val])
    for row in rows:
        if row["split"] == "train" and (row["organization"], row["employee_id"]) in val_people:
            row["split"] = "val"
    text = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    _write(MORPHEUS_DAYS, text)
    counts = {split: {"people": set(), "attack": 0, "normal": 0} for split in ("train", "val", "test")}
    for row in rows:
        bucket = counts[row["split"]]
        bucket["people"].add((row["organization"], row["employee_id"]))
        bucket[row["label"]] += 1
    summary = json.loads(MORPHEUS_SUMMARY.read_text(encoding="utf-8"))
    summary["validation_seed"] = MORPHEUS_VAL_SEED
    summary["validation_rule"] = "One quarter of the frozen training people, shuffled with seed 11. The test people stay as frozen."
    summary["by_split"] = {
        split: {
            "people": len(counts[split]["people"]),
            "attack": counts[split]["attack"],
            "normal": counts[split]["normal"],
        }
        for split in ("train", "val", "test")
    }
    summary["sha256"] = hashlib.sha256(MORPHEUS_DAYS.read_bytes()).hexdigest()
    _write(MORPHEUS_SUMMARY, json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    return summary


if __name__ == "__main__":
    print(json.dumps({"cert": prepare_cert(), "morpheus": prepare_morpheus()["by_split"]}, ensure_ascii=False, indent=2))
