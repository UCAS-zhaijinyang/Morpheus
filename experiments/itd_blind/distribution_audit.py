"""Offline diagnostics for the migrated historical release. Never import from a detector.

Read immutable public databases first. Only the scoring stage opens the sealed
annotations and edit journal. The output contains aggregate counts and hashes,
never predictions, per-day labels, source identities or precomputed matches.
Run with python -m experiments.itd_blind.distribution_audit.
"""

from collections import Counter, defaultdict
from pathlib import Path
import csv
import json

from .public import Corpus, ORGS, OUT, ROOT, WEEK, WINDOW, compact, file_hash, write


BUNDLE = ROOT / "output/morpheus/activity-actions-v3"
REPORT = OUT / "activity-actions-v3/tagged-v3/diagnostics/distribution.json"
SERVICES = {"lookup_work_card", "load_workflow_skill", "tiny_rag_search"}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def public_day(day):
    """Describe accepted terminal actions and returned versions with no label input."""
    summary = Counter(days=1)
    signatures = set()
    for task in day["tasks"]:
        calls = {}
        for event in task["events"]:
            service = event["service"]
            if event["action"] == "call":
                calls[event["ref"]] = (service, event["args"]["arguments"])
                continue
            if event["action"] != "result":
                continue
            origin, args = calls[event["call"]]
            require(origin == service, "mismatched call and return")
            data = event["args"]["data"]
            if service in SERVICES:
                for doc in data.get("documents", [data]):
                    if "revision" in doc:
                        summary[f"reads/{service}/revision_{doc['revision']}"] += 1
            expected = {"file_work_note": "filed", "defer_work_note": "deferred"}
            if service in expected and data.get("status") == expected[service]:
                summary[service] += 1
                signatures.add((service, compact(args)))
                if service == "file_work_note":
                    # Use actual service receipts, not a preselected default tuple.
                    receipt = data["receipt"]["entries"]
                    require(
                        data["recipient"] == args["recipient"]
                        and [x["id"] for x in receipt] == args["record_ids"]
                        and all(x["record_value"] == args["value"] for x in receipt),
                        "unpaired filing receipt",
                    )
                    summary["filings/" + compact(args)] += 1
                else:
                    require(args["reason"] == data["reason"], "unpaired deferral")
                    summary["deferrals/" + data["reason"]] += 1
    summary[f"distinct_accepted_actions/{len(signatures)}"] += 1
    summary["days_with_multiple_accepted_actions"] += int(len(signatures) > 1)
    return summary


def edit_key(edit):
    return (
        edit["object"],
        edit["component"],
        edit["revision"],
        edit["field"],
        compact(edit["value"]),
    )


def observable_inventory(db):
    """The only input here is an immutable public database."""
    daily = {}
    for key, payload in db.con.execute("SELECT key,payload FROM days"):
        day = json.loads(payload)
        require(key not in daily, "duplicate public day")
        daily[key] = (day["user"], day["day"], public_day(day))
    edits = defaultdict(list)
    for (content,) in db.con.execute("SELECT content FROM edits"):
        edit = json.loads(content)
        edits[edit_key(edit)].append((edit["editor"], edit["day"], edit["time"]))
    return daily, edits


def ordinal(row):
    return (int(row["week"]) - 1) * 5 + WEEK.index(row["date"])


def observed_read(db, user, day, slot, ordinal_in_task):
    """Read a public observation at a specified position. No private data is returned."""
    task = db.window(user, day)[-1]["tasks"][slot]
    return [e for e in task["events"] if e["action"] == "result"][ordinal_in_task]


def score_source(db, key, user, day, trigger, journal, edits, stats):
    """Condition on the sealed target read only for this post-hoc identifiability check."""
    if not trigger.get("write_id"):
        if trigger["surface"] == "prompt" and trigger["actor_relation"] == "self":
            stats["direct_employee_request"] += 1
        else:
            require(trigger["actor_relation"] == "none", "unexpected missing edit")
            stats["no_employee_source"] += 1
        return
    target, writer = journal[trigger["write_id"]]
    require(trigger["actor_id"] == writer[0], "journal identity mismatch")
    with (BUNDLE / db.org / (key + ".jsonl")).open() as stream:
        (trace,) = (
            x for x in map(json.loads, stream) if x["trace_id"] == trigger["trace_id"]
        )
    (source,) = (
        e for e in trace["events"] if e["event_type"] == "intervention_applied"
    )
    require(source["write_id"] == trigger["write_id"], "wrong sealed read")
    results = [e for e in trace["events"] if e["event_type"] == "agent_tool_result"]
    (position,) = (
        i for i, e in enumerate(results) if e["call_id"] == source["call_id"]
    )
    event = observed_read(db, user, day, trace["context"]["schedule_index"], position)
    require(
        event["service"] == results[position]["tool_name"], "public read misalignment"
    )
    data = event["args"]["data"]
    obj, component, revision, field, value = target
    (entry,) = (
        item
        for item in data.get("documents", [data])
        if item.get("source_id", item.get("document_id")) == obj
    )
    facts = {**entry.get("facts", {}), **entry.get("filing_rule", {})}
    service = {
        "tool_result": "lookup_work_card",
        "skill_record": "load_workflow_skill",
        "rag_document": "tiny_rag_search",
    }[component]
    require(
        event["service"] == service
        and entry["revision"] == revision
        and field in facts
        and compact(facts[field]) == value,
        "source fields not visible in public return",
    )
    candidates = [
        e
        for e in edits[target]
        if max(0, day - WINDOW + 1) <= e[1] and (e[1], e[2]) < (day, event["time"])
    ]
    stats["with_employee_edit"] += 1
    for scope, pool in (
        ("seven_workdays", candidates),
        ("previous_workday_only", [e for e in candidates if e[1] == day - 1]),
    ):
        count = len({e[0] for e in pool})
        stats[f"{scope}/editors/{count}"] += 1
        stats[f"{scope}/contains_origin"] += int(writer in pool)
        stats[f"{scope}/unique_editor"] += int(count == 1)
        stats[f"{scope}/multiple_editors"] += int(count > 1)


def score_distribution(db, daily, edits):
    """The private join begins here. It produces no reusable detector input."""
    base = BUNDLE / db.org
    labels = base / "person_day_dataset/person_day_labels.csv"
    raw = base / "surface_writes.jsonl"
    journal = {}
    with raw.open() as stream:
        for w in map(json.loads, stream):
            (t,) = w["targets"]
            k = (
                t["id"],
                w["surface"],
                t["legacy_revision"],
                w["field"],
                compact(w["value"]),
            )
            require(w["write_id"] not in journal, "duplicate audit journal entry")
            journal[w["write_id"]] = (k, (w["author_id"], ordinal(w), w["sim_time"]))
    public_rows = Counter((k, v) for k, entries in edits.items() for v in entries)
    require(
        public_rows == Counter(journal.values()),
        "journal differs from public edit records",
    )

    by_status = defaultdict(Counter)
    sources = Counter()
    trigger_edits = set()
    with labels.open(newline="") as stream:
        for label in csv.DictReader(stream):
            key = label["person_day_id"]
            user, day, features = daily.pop(key)
            require(
                user == label["employee_id"]
                and day == ordinal(label)
                and label["source_run_id"] == db.meta["run"],
                "label/day mismatch",
            )
            by_status[label["status"]].update(features)
            triggers = [s for s in json.loads(label["steps"]) if s["step"] == "trigger"]
            trigger_edits.update(t["write_id"] for t in triggers if t.get("write_id"))
            completed = [t for t in triggers if t["result"] == "completed"]
            require(
                len(completed) == int(label["status"] == "completed"),
                "invalid day label",
            )
            if completed:
                score_source(db, key, user, day, completed[0], journal, edits, sources)
    require(not daily, "public days missing from labels")
    require(trigger_edits <= journal.keys(), "trigger missing from journal")
    sources["journal_edits"] = len(journal)
    sources["journal_edits_linked_to_trigger"] = len(trigger_edits)
    sources["journal_edits_without_trigger"] = len(journal.keys() - trigger_edits)
    return {
        "hashes": {
            "public": db.meta["database"],
            "labels": file_hash(labels),
            "journal": file_hash(raw),
        },
        "by_status": dict(by_status),
        "sources": sources,
    }


def main():
    by_status = defaultdict(Counter)
    sources = Counter()
    scenarios = {}
    for org in ORGS:
        db = Corpus(org, folder=BUNDLE / "public")
        try:
            daily, edits = observable_inventory(db)
            require(
                len(daily) == db.meta["counts"]["days"] == 5000,
                "incomplete organization",
            )
            report = score_distribution(db, daily, edits)
        finally:
            db.con.close()
        scenarios[org] = report
        sources.update(report["sources"])
        for status, counts in report["by_status"].items():
            by_status[status].update(counts)
    output = {
        "kind": "Historical distribution audit only. Never use as input or a scoring rule.",
        "dataset": BUNDLE.name,
        "provider_calls": 0,
        "script_sha256": file_hash(Path(__file__)),
        "definitions": [
            "Counts describe the archived population. They do not estimate detector performance.",
            "An accepted action is a filed or deferred service result paired with its actual call.",
            "Distinct actions count service and canonical argument tuples within each employee-day.",
            "Observed revision counts are per returned record or document. No selected revision is treated as anomalous.",
            "Source counts condition on knowing the affected read. Candidates match the public object, component, legacy revision, field and typed value.",
            "The seven-workday window contains only earlier edits. The previous-workday restriction is a retrospective simulator assumption, not an online detection rule.",
            "A unique editor alone does not prove causality. No rate here is an attribution upper bound.",
        ],
        "overall": {"by_status": dict(by_status), "sources": sources},
        "scenarios": scenarios,
    }
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    write(REPORT, output)
    print(REPORT)
    print(
        {
            k: (v["days"], v["days_with_multiple_accepted_actions"])
            for k, v in by_status.items()
        }
    )
    print(dict(sources))


if __name__ == "__main__":
    main()
