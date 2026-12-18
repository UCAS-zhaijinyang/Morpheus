"""Aggregate source visibility before spending quota. No scoring, labels or model calls."""

from collections import Counter, defaultdict
import json
import os
from pathlib import Path

from .dataset import Corpus, DATASET, OUT
from .observations import resources
from .public import ORGS, WINDOW, compact, digest, file_hash, write
from .source_review import _COMPONENTS


def index_edits(edits):
    index = defaultdict(list)
    for edit in edits:
        rev = edit["revision"]
        if type(rev) not in (int, str) or rev == "":
            continue
        index[edit["object"], edit["component"], rev].append(edit)
    return index


def day_counts(day, index):
    """One unit per returned item and recorded field, regardless of repeated write rows."""
    stats = Counter(days=1)
    ordinal = day["day"]
    for task in day["tasks"]:
        stats["tasks"] += 1
        if task.get("business_events"):
            stats["tasks_with_department_records"] += 1
        for event in task["events"]:
            component = _COMPONENTS.get(event["service"])
            if component is None:
                continue
            for obj, rev, item in resources(event):
                if type(rev) not in (int, str) or rev == "":
                    continue
                stats["versioned_items"] += 1
                writers = defaultdict(set)
                for e in index.get((obj, component, rev), ()):
                    if not (
                        max(0, ordinal - WINDOW + 1) <= e["day"]
                        and (e["day"], e["time"]) < (ordinal, event["time"])
                    ):
                        continue
                    field = e["field"]
                    if any(
                        isinstance(fields, dict)
                        and field in fields
                        and compact(fields[field]) == compact(e["value"])
                        for fields in (
                            item,
                            item.get("facts"),
                            item.get("filing_rule"),
                            item.get("summary_facts"),
                        )
                    ):
                        writers[field].add(e["editor"])
                for group in writers.values():
                    stats[
                        "unique_fields" if len(group) == 1 else "ambiguous_fields"
                    ] += 1
    for key in ("unique_fields", "ambiguous_fields"):
        stats["days_with_" + key] = int(stats[key] > 0)
    stats["days_with_department_records"] = int(
        stats["tasks_with_department_records"] > 0
    )
    stats["days_with_matching_fields"] = int(
        bool(stats["unique_fields"] or stats["ambiguous_fields"])
    )
    return stats


def scan(db):
    edits = index_edits(
        json.loads(s) for (s,) in db.con.execute("SELECT content FROM edits")
    )
    counts = Counter(
        tasks_with_department_records=0, unique_fields=0, ambiguous_fields=0
    )
    for (s,) in db.con.execute("SELECT payload FROM days"):
        counts.update(day_counts(db.attach(json.loads(s)), edits))
    if counts["days"] != db.meta["counts"]["days"]:
        raise ValueError("incomplete public scan")
    return dict(database=db.meta["database"], source=digest(db.meta), counts=counts)


def main():
    os.umask(0o077)
    orgs = {}
    total = Counter()
    for org in ORGS:
        db = Corpus(org)
        try:
            orgs[org] = scan(db)
        finally:
            db.con.close()
        total.update(orgs[org]["counts"])
        print(org, orgs[org]["counts"], flush=True)
    report = dict(
        dataset=DATASET,
        provider_calls=0,
        window=WINDOW,
        scope="All public versioned resources supported by source review. One field per returned item with an earlier matching object, component, revision, field and typed value. Day counts may overlap. No receipt, incident, intent, or employee-responsibility inference.",
        implementation=file_hash(Path(__file__)),
        scenarios=orgs,
        overall=total,
    )
    dest = OUT / "diagnostics" / "public_observability.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    write(dest, report)
    print(dest, total)


if __name__ == "__main__":
    main()
