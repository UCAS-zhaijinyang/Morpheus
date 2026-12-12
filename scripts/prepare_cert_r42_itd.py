#!/usr/bin/env python3
"""Rebuild the CERT r4.2 ITD set to the Morpheus mixed-set size.

Keep 750 answer-key actor days and 1,500 non-attack days from those same
actors. Split the actors 60/20/20 so train, validation, and test each contain
actors, and every selected day of an actor stays in that actor's split.
"""

from __future__ import annotations

import csv
import hashlib
import json
import random
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

csv.field_size_limit(sys.maxsize)

WORKSPACE = Path(__file__).resolve().parents[2]
FEATURES = WORKSPACE / "output" / "cert-r4.2" / "detection" / "svm_features.csv"
INDEX = WORKSPACE / "ccfa-workfiles" / "cert" / "r4.2" / "work" / "index.sqlite"
NATIVE = WORKSPACE / "ccfa-workfiles" / "cert" / "r4.2" / "source" / "native"
OUT = WORKSPACE / "output" / "itd" / "cert-r4.2"
SEED = "CERT-r4.2-itd-750"
ATTACK_DAYS = 750
NORMAL_PER_ATTACK = 2
ORDER = ("logon", "device", "file", "email", "http")
COLUMNS = {
    "logon": ["id", "date", "user", "pc", "activity"],
    "device": ["id", "date", "user", "pc", "activity"],
    "file": ["id", "date", "user", "pc", "filename", "content"],
    "email": ["id", "date", "user", "pc", "to", "cc", "bcc", "from", "size", "attachments", "content"],
    "http": ["id", "date", "user", "pc", "url", "content"],
}
DETAIL = {
    "logon": [],
    "device": [],
    "file": ["filename", "content"],
    "email": ["content", "attachments"],
    "http": ["url", "content"],
}


def iso_day(stamp: str) -> str:
    return f"{stamp[6:10]}-{stamp[0:2]}-{stamp[3:5]}"


def clock(stamp: str) -> str:
    return stamp[11:19]


def action_of(mode: str, row: dict) -> str:
    if mode in {"logon", "device"}:
        return row["activity"].strip().lower()
    return {"file": "file", "email": "email", "http": "visit"}[mode]


def detail_of(mode: str, row: dict) -> str:
    parts = []
    for column in DETAIL[mode]:
        value = (row.get(column) or "").strip()
        if value:
            parts.append(value)
    return "\n".join(parts)


def select(rng: random.Random) -> tuple[list[tuple[str, str, str]], dict[str, str]]:
    attack = defaultdict(set)
    with FEATURES.open(encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            if row["label"] == "1":
                attack[row["user"]].add(row["date"])
    con = sqlite3.connect(INDEX)
    clean = defaultdict(set)
    for user in attack:
        for _person, day, answer_rows, _rows in con.execute(
            "SELECT person_id, local_date, SUM(answer_row_count), SUM(row_count) "
            "FROM day_presence WHERE person_id=? GROUP BY local_date",
            (user,),
        ):
            if int(answer_rows or 0) == 0 and day not in attack[user]:
                clean[user].add(day)
    attack_keys = sorted((user, day) for user, days in attack.items() for day in days)
    chosen_attack = rng.sample(attack_keys, ATTACK_DAYS)
    per_user = defaultdict(int)
    for user, _day in chosen_attack:
        per_user[user] += 1
    chosen_normal = []
    for user, count in sorted(per_user.items()):
        pool = sorted(clean[user])
        need = NORMAL_PER_ATTACK * count
        if len(pool) < need:
            raise SystemExit(f"{user} has {len(pool)} clean days, needs {need}")
        for day in rng.sample(pool, need):
            chosen_normal.append((user, day))
    users = sorted(per_user)
    rng.shuffle(users)
    n = len(users)
    n_train = n * 60 // 100
    n_val = n * 20 // 100
    split_of = {}
    for user in users[:n_train]:
        split_of[user] = "train"
    for user in users[n_train:n_train + n_val]:
        split_of[user] = "val"
    for user in users[n_train + n_val:]:
        split_of[user] = "test"
    rows = [("attack", user, day) for user, day in chosen_attack]
    rows += [("normal", user, day) for user, day in chosen_normal]
    return rows, split_of


def extract(selected: dict[tuple[str, str], dict]) -> None:
    events: dict[tuple[str, str], list] = defaultdict(list)
    for mode in ORDER:
        path = NATIVE / f"{mode}.csv"
        kept = 0
        with path.open(encoding="latin1", newline="", errors="replace") as handle:
            reader = csv.DictReader(handle)
            if reader.fieldnames != COLUMNS[mode]:
                raise SystemExit(f"{mode} header is {reader.fieldnames}")
            for row in reader:
                key = (row["user"], iso_day(row["date"]))
                if key not in selected:
                    continue
                event = {"time": clock(row["date"]), "modality": "web" if mode == "http" else mode, "action": action_of(mode, row)}
                detail = detail_of(mode, row)
                if detail:
                    event["detail"] = detail
                events[key].append(event)
                kept += 1
        print(f"kept {mode}: {kept}", flush=True)
    missing = [key for key in selected if key not in events]
    if missing:
        raise SystemExit(f"{len(missing)} selected days have no events")
    destination = OUT / "person_day_input.csv"
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(".csv.partial")
    with temporary.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["person_id_hash", "local_date", "events"], lineterminator="\n")
        writer.writeheader()
        for user, day in sorted(selected):
            payload = sorted(events[(user, day)], key=lambda event: (event["time"], event["modality"], event["action"]))
            writer.writerow({
                "person_id_hash": hashlib.sha256(("CERT:r4.2:person:" + user).encode()).hexdigest(),
                "local_date": day,
                "events": json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            })
    temporary.replace(destination)


def main() -> None:
    rng = random.Random(SEED)
    labeled, split_of = select(rng)
    selected = {}
    lines = []
    counts = {split: {"people": set(), "attack": 0, "normal": 0} for split in ("train", "val", "test")}
    for label, user, day in sorted(labeled, key=lambda item: (split_of[item[1]], item[0], item[1], item[2])):
        split = split_of[user]
        selected[(user, day)] = {"label": label, "split": split}
        counts[split]["people"].add(user)
        counts[split][label] += 1
        lines.append(json.dumps({
            "dataset": "cert-r4.2",
            "user": user,
            "date": day,
            "label": label,
            "split": split,
            "person_id_hash": hashlib.sha256(("CERT:r4.2:person:" + user).encode()).hexdigest(),
        }, ensure_ascii=False))
    OUT.mkdir(parents=True, exist_ok=True)
    manifest = OUT / "day_set.jsonl"
    temporary = manifest.with_suffix(".jsonl.partial")
    temporary.write_text("\n".join(lines) + "\n", encoding="utf-8")
    temporary.replace(manifest)
    print("selected", len(selected), "extracting events", flush=True)
    extract(selected)
    summary = {
        "dataset": "cert-r4.2",
        "seed": SEED,
        "attack_days": sum(item["label"] == "attack" for item in selected.values()),
        "normal_days": sum(item["label"] == "normal" for item in selected.values()),
        "people": len(split_of),
        "rule": "750 answer-key actor days and two non-attack days from the same actor for each. Actors are split 60/20/20.",
        "by_split": {
            split: {
                "people": len(counts[split]["people"]),
                "attack": counts[split]["attack"],
                "normal": counts[split]["normal"],
            }
            for split in ("train", "val", "test")
        },
        "sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
    }
    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
