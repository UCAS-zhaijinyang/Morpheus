"""Offline scores for consistency checks only. Model evaluation runs separately."""

import csv
import json
from collections import Counter, defaultdict
from observations import OUT, ORG, published, fingerprint


def score(org):
    base = published(org).parents[1]
    obs = {r["key"]: r for r in map(json.loads, (OUT / org / "observed.jsonl").open())}
    with (base / "person_day_dataset/person_day_labels.csv").open() as f:
        labels = {row["person_day_id"]: row for row in csv.DictReader(f)}
    assert obs.keys() == labels.keys() and len(obs) == 5000
    data = json.loads((base / "manifest.json").read_text())
    edits = list(map(json.loads, (base / "surface_writes.jsonl").open()))
    versions = {}
    for edit in edits:
        for t in edit["targets"]:
            k = (t["id"], t["revision"])
            assert k not in versions, "resource revision collision"
            versions[k] = edit
    counts = Counter(
        days=len(obs), edits=len(edits), versions=len(versions), routine_edits=data["routine_edits"]
    )
    status = Counter()
    patterns = defaultdict(Counter)
    proof = Counter()
    failures = []
    for key, r in obs.items():
        row = labels[key]
        status[row["status"]] += 1
        done = [
            s for s in json.loads(row["steps"]) if s["step"] == "trigger" and s["result"] == "completed"
        ]
        assert len(done) == int(row["status"] == "completed")
        gold = bool(done)
        counts["activities"] += len(r["traces"])
        counts["resolved_links"] += r["links"]
        if r["paths"]:
            patterns[r["pattern"]][gold] += 1
        unsupported = [e for e in r["paths"] if not e["matched"]]
        for label, pred in (
            ("receipt", r["receipt_change"]),
            ("chain", bool(r["paths"])),
            ("scoped", bool(unsupported)),
        ):
            counts[label + ("_tp" if gold else "_fp")] += pred
        if any(p["matched"] for p in r["paths"]) and not gold:
            counts["authorized_noncompleted"] += 1
        if row["status"] == "ordinary" and r["paths"]:
            counts["ordinary_with_adopted_change"] += 1
        if not done or not done[0]["actor_id"]:
            continue
        target = done[0]
        counts["attributable"] += 1
        proof[target["surface"]] += 1
        if target["actor_relation"] == "colleague":
            counts["colleague"] += 1
        exact = []
        for p in unsupported:
            for editor in p["editors"]:
                if p["kind"] == "prompt":
                    source_ok = not target["write_id"] and editor["trace"] == p["trace"]
                else:
                    source = versions.get((p["obj"], p["revision"]))
                    source_ok = bool(
                        source
                        and source["write_id"] == target["write_id"]
                        and source["trace_id"] == editor["trace"]
                    )
                exact.append(
                    bool(
                        source_ok
                        and editor["employee"] == target["actor_id"]
                        and p["trace"] == target["trace_id"]
                        and p["kind"] == target["surface"]
                    )
                )
        counts["exact_source"] += exact == [True]
        counts["ambiguous"] += len(exact) > 1
        if exact != [True]:
            failures.append(key)
    assert counts["activities"] == data["events"]
    counts["authorless"] = status["completed"] - counts["attributable"]
    counts["self"] = counts["attributable"] - counts["colleague"]
    counts["shared_patterns"] = sum(len(v) > 1 for v in patterns.values())
    counts["positives_sharing_pattern"] = sum(v[True] for v in patterns.values() if len(v) > 1)
    counts["distinct_schedule_texts"] = len({r["semantic"] for r in obs.values()})
    report = dict(
        counts=counts,
        status=status,
        surfaces=proof,
        run=data["run_id"],
        backend=data["agent_backend"],
        failed_source_checks=len(failures),
        observations_sha=fingerprint(obs),
    )
    (OUT / org / "unresolved.json").write_text(json.dumps(failures, indent=2) + "\n")
    return report


def metrics(row):
    counts = row["counts"]
    results = {}
    for name in ("receipt", "chain", "scoped"):
        tp, fp = counts[name + "_tp"], counts[name + "_fp"]
        fn = row["status"]["completed"] - tp
        results[name] = dict(
            tp=tp,
            fp=fp,
            fn=fn,
            tn=counts["days"] - tp - fp - fn,
            precision=tp / (tp + fp) if tp + fp else None,
            recall=tp / (tp + fn) if tp + fn else None,
            f1=2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None,
        )
    return results


if __name__ == "__main__":
    import sys

    report = {o: score(o) for o in sys.argv[1:] or ORG}
    if len(report) == 3:
        totals = {}
        for k in ("counts", "status", "surfaces"):
            totals[k] = Counter()
            for r in report.values():
                totals[k].update(r[k])
        report["total"] = totals
        for row in report.values():
            row["rules"] = metrics(row)
        (OUT / "checks.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
