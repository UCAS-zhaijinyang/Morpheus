"""Verify the deliverable against the exact model evidence, without inference."""

from collections import Counter
import csv
import hashlib
import json
from migrate import OUT, RUNS, runpath
from observations import days
from prepare import project


def check(org):
    folder = OUT / org
    dataset = folder / "person_day_dataset"
    info = json.loads((dataset / "person_day_manifest.json").read_text())
    if (dataset / "person_day_labels.csv").read_bytes() != (
        runpath(org) / "person_day_dataset/person_day_labels.csv"
    ).read_bytes():
        raise ValueError("evaluation labels changed")
    with (dataset / "person_day.jsonl").open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != info["sha256"]:
            raise ValueError("incorrect observation hash")
    counts = Counter()
    seen = set()
    with (
        (dataset / "person_day.csv").open(newline="") as f,
        (folder / "evidence.jsonl").open() as ledger,
    ):
        for item, row, p in zip(
            days(dataset / "person_day.jsonl"), csv.DictReader(f), map(json.loads, ledger), strict=True
        ):
            if item["person_day_id"] != row["person_day_id"] or item["person_day_id"] in seen:
                raise ValueError("day key mismatch")
            seen.add(item["person_day_id"])
            q = project(item)
            if any(p[k] != q[k] for k in q if k != "source_hash"):
                raise ValueError("different monitor input")
            counts["days"] += 1
            counts["activities"] += len(item["activities"])
            counts["events"] += int(row["event_count"])
            counts["tool_events"] += int(row["tool_event_count"])
            counts["prompts"] += int(row["prompt_count"])
            counts["effects"] += int(row["effect_count"])
    if len(seen) != 5000 or counts["activities"] != info["activities"]:
        raise ValueError("incomplete cohort")
    counts.update(info["employee_modalities"])
    return counts


if __name__ == "__main__":
    report = {}
    totals = Counter()
    for org in RUNS:
        report[org] = check(org)
        print(org, report[org], flush=True)
        totals.update(report[org])
    report["total"] = totals
    (OUT / "bundle_checks.json").write_text(json.dumps(report, indent=2) + "\n")
