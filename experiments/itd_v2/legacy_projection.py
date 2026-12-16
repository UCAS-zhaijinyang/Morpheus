"""Replay the frozen field-only v1 projector, unchanged, on the new simulator runs."""

import csv
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

from observations import ORG, OUT, published

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "itd"))
from project import digest, project_activity
from evidence import day_view, lineage


def project(org):
    base = published(org).parents[1]
    seen = set()
    target = OUT / org / "legacy_ledger.jsonl"
    with (
        (base / "person_day_dataset/person_day.csv").open() as raw,
        target.with_suffix(".partial").open("w") as out,
    ):
        for row in csv.DictReader(raw):
            key = row["person_day_id"]
            if key in seen or row["status"] != "complete" or row["source_run_id"] != base.name:
                raise ValueError("invalid employee day")
            seen.add(key)
            path = base / row["employee_id"] / f"week_{row['week']}" / (row["date"] + ".jsonl")
            with path.open() as src:
                activities = [project_activity(json.loads(line)) for line in src if line.strip()]
            if sorted(a["trace"] for a in activities) != sorted(json.loads(row["trace_ids"])):
                raise ValueError("activity list mismatch")
            d = dict(acts=sorted(activities, key=lambda a: a["time"]), user=row["employee_id"], day=0)
            # Only the existence of a chain is tested. No editor lookup is needed.
            item = dict(key=key, ledger=digest(day_view(d)), alert=bool(lineage(d, defaultdict(list))))
            out.write(json.dumps(item) + "\n")
    if len(seen) != 5000:
        raise ValueError("incomplete scenario")
    target.with_suffix(".partial").replace(target)


def measure(org, views):
    with (OUT / org / "legacy_ledger.jsonl").open() as src:
        obs = {r["key"]: r for r in map(json.loads, src)}
    with (published(org).parent / "person_day_labels.csv").open() as src:
        labels = {row["person_day_id"]: row["status"] == "completed" for row in csv.DictReader(src)}
    if len(obs) != 5000 or labels.keys() != obs.keys():
        raise ValueError("incomplete comparison")
    counts = Counter()
    for k, r in obs.items():
        views[r["ledger"]][labels[k]] += 1
        counts[("t" if labels[k] == r["alert"] else "f") + ("p" if r["alert"] else "n")] += 1
    return counts


if __name__ == "__main__":
    for org in ORG:
        project(org)
        print("Projected", org, flush=True)
    views = defaultdict(Counter)
    scores = {org: measure(org, views) for org in ORG}
    scores["total"] = sum(scores.values(), Counter())
    result = dict(
        rule=scores,
        distinct_ledgers=len(views),
        mixed_ledgers=sum(len(c) > 1 for c in views.values()),
        completed_in_mixed_ledgers=sum(c[True] for c in views.values() if len(c) > 1),
        largest_equivalence_class=max(sum(c.values()) for c in views.values()),
    )
    (OUT / "legacy_comparison.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))
