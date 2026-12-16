"""After scoring, check what privileged historical instrumentation could recover.

The dependency tags being checked were recorded on simulator-only intervention
events. They cannot be evidence for a fair public detector. Only aggregate
diagnostics are released. No read, candidate set, score or OOF file is modified.
"""

from collections import Counter
import csv
import hashlib
import json
from detect import TARGET, RUNS, groups
from project import runpath
from verify import predictions
from evaluate import label_index


def existing_dependency(activity, edge):
    if edge["kind"] == "prompt":
        return (
            edge["trace"]
            if any(
                e["event_id"] == edge["read"] and e["event_type"] == "employee_prompt"
                for e in activity["events"]
            )
            else None
        )
    events = activity["events"]
    positions = {e["event_id"]: i for i, e in enumerate(events)}
    read = events[positions[edge["read"]]]
    request = read["call_id"]
    if not (
        positions[request]
        < positions[edge["read"]]
        < positions[edge["call"]]
        < positions[edge["receipt"]]
    ):
        raise ValueError("not a causal read")
    refs = set()
    for event in events[positions[request] + 1 : positions[edge["read"]]]:
        if event.get("call_id") != request:
            continue
        # No actor ID, scenario intent, private write ID, or downstream outcome
        # participates in the lookup. This is still privileged information.
        refs.update((event.get("trace_tag") or {}).get("source_trace_ids") or [])
    candidates = {r["trace"] for r in edge["candidates"]}
    return next(iter(refs)) if len(refs) == 1 and refs <= candidates else None


def measure(org):
    base = runpath(org)
    preds = predictions(org, "attribution")
    with (TARGET / f"{org}.attribution.oof.csv").open() as f:
        alerts = {r["key"]: int(r["pred"]) for r in csv.DictReader(f)}
    results = []
    for group in groups(org).values():
        for d in group:
            if not d["edges"]:
                continue
            with (base / (d["key"] + ".jsonl")).open() as f:
                acts = {a["trace_id"]: a for a in map(json.loads, f)}
            for edge in d["edges"]:
                ref = existing_dependency(acts[edge["trace"]], edge)
                chosen = preds[d["key"]]["edge"] == edge
                results.append((d["key"], edge, ref, chosen))
    # Only now compare historical dependency tags to the sealed annotation.
    labels, _ = label_index(org)
    with (base / "surface_writes.csv").open() as f:
        writes = {r["trace_id"]: r["write_id"] for r in csv.DictReader(f)}
    counts = Counter(eligible=sum(bool(v["author"]) for v in labels.values()))
    seen = set()
    for key, edge, ref, chosen in results:
        g = labels[key]
        if not g["author"]:
            continue
        if key in seen:
            raise ValueError("multiple paths need explicit day-level reconciliation")
        seen.add(key)
        counts["direct_prompt" if edge["kind"] == "prompt" else "component"] += 1
        counts["privileged_unique_trace"] += bool(ref)
        principal = next((r["user"] for r in edge["candidates"] if r["trace"] == ref), None)
        valid = bool(
            ref
            and edge["trace"] == g["trace"]
            and edge["kind"] == g["surface"]
            and principal == g["author"]
            and (
                (edge["kind"] == "prompt" and ref == edge["trace"])
                or (g["link"] and writes.get(ref) == g["link"])
            )
        )
        counts["verified_instrumented_path"] += valid
        counts["verified_among_public_ties"] += valid and edge["status"] == "ambiguous"
        counts["posthoc_selected_and_verified"] += valid and chosen
        counts["posthoc_alert_selected_and_verified"] += valid and chosen and alerts[key]
    return counts


def main():
    report = json.loads((TARGET / "metrics.json").read_text())
    for f, h in report["predictions_sha256"].items():
        if hashlib.sha256((TARGET / f).read_bytes()).hexdigest() != h:
            raise ValueError("predictions changed after replay")
    result = {org: measure(org) for org in RUNS}
    total = Counter()
    for row in result.values():
        total.update(row)
    result["total"] = total
    result["scope"] = (
        "privileged historical dependency audit only, excluded from detector inputs and scores"
    )
    (TARGET / "audit_only.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
