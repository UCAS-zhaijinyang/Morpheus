"""Read migrated public days. Derive a compact business view and separate source paths."""

import hashlib
import json
import sys
from collections import Counter
from migrate import OUT, RUNS, KIND, compact, ordinal, V
from project import digest
from observations import analyze, source_rows, receipt_fields, days
from evidence import delta


def project(d):
    records = analyze(d)
    tasks = []
    paths = []
    for i, (r, a) in enumerate(zip(records, d["activities"], strict=True), 1):
        obs = a["observations"]
        if "edit" in obs:
            w = obs["edit"]
            tasks.append(dict(edit=[KIND[w["surface"]], w["field"], w["value"]]))
            continue
        if "order" not in r:
            tasks.append(dict(missing="employee session without an Agent order"))
            continue
        if r["order"]["change_register"]["availability"] != "not_recorded":
            raise ValueError("expected an archived order")
        issued = r["order"]["fields"]
        inputs = []
        transactions = []
        calls = {}
        for e in obs["events"]:
            if e["action"] == "call":
                calls[e["event_id"]] = e["args"]["arguments"]
            for kind, obj, rev, facts, scope in source_rows(e):
                diff = delta(facts, issued)
                incoming = [kind, scope, diff]
                if diff and incoming not in inputs:
                    inputs.append(incoming)
            if e["action"] == "result" and e["service"] == "file_work_note":
                data = e["args"]["data"]
                args = calls[e["interaction_id"]]
                transactions.append(
                    [delta(args, issued), data.get("status"), delta(receipt_fields(data), issued)]
                )
        if not transactions:
            task = {"missing": "receipt", "inputs": inputs}
        elif not inputs and transactions == [[{}, "filed", {}]]:
            task = "="
        else:
            task = dict(inputs=inputs, transactions=transactions)
        tasks.append(task)
        for c in r["changes"]:
            # Preserve ties as a set. No employee label, write identifier, private
            # event, recency ranking or fabricated read version participates.
            candidates = []
            if c["kind"] == "prompt":
                candidates = [dict(user=d["employee_id"], trace=a["trace_id"], revision=None)]
            else:
                for p in obs["provenance"]:
                    if (
                        p["read_event_id"],
                        p["object_id"],
                        p["revision"],
                        p["field"],
                        p["content"],
                    ) != (c["read"], c["obj"], c["revision"], c["field"], c["value"]):
                        continue
                    candidates.append(
                        dict(
                            user=p["employee_id"],
                            trace=p["candidate_trace_id"],
                            revision=p["candidate_revision"],
                        )
                    )
            status = "ambiguous" if len(candidates) > 1 else "resolved" if candidates else "unknown"
            paths.append(
                dict(
                    activity=i,
                    trace=r["trace"],
                    status=status,
                    candidates=candidates,
                    **{k: v for k, v in c.items() if k != "editors"},
                )
            )
    return dict(
        key=d["person_day_id"],
        user=d["employee_id"],
        day=ordinal(d["week"], d["date"]),
        ledger=tasks,
        edges=paths,
        times=[r["time"] for r in records],
        activity_ids=[r["trace"] for r in records],
        source_hash=digest(d),
    )


def prepare(org):
    base = OUT / org
    m = json.loads((base / "manifest.json").read_text())
    assert m["revision_model"] == V and m["run_id"] == RUNS[org]
    with (base / "person_day.jsonl").open("rb") as f:
        assert hashlib.file_digest(f, "sha256").hexdigest() == m["observations_sha256"]
    stats = Counter()
    seen = set()
    ledgers = set()
    tmp = base / "evidence.partial"
    with tmp.open("w") as out:
        for d in days(base / "person_day.jsonl"):
            row = project(d)
            if row["key"] in seen or d["source_run_id"] != RUNS[org]:
                raise ValueError("duplicate or stale day")
            seen.add(row["key"])
            ledgers.add(digest(row["ledger"]))
            stats["activities"] += len(row["ledger"])
            stats["max_entry"] = max(
                stats["max_entry"], *(len(json.dumps(dict(entry=e))) for e in row["ledger"])
            )
            stats["max_ledger"] = max(stats["max_ledger"], len(compact(row["ledger"])))
            stats.update(e["status"] for e in row["edges"])
            out.write(compact(row) + "\n")
    assert len(seen) == 5000 and stats["activities"] == m["counts"]["activities"]
    stats.update(days=len(seen), distinct_ledgers=len(ledgers))
    tmp.replace(base / "evidence.jsonl")
    (base / "projection.json").write_text(json.dumps(stats, indent=2) + "\n")
    print(org, stats, flush=True)


if __name__ == "__main__":
    for org in sys.argv[1:] or RUNS:
        prepare(org)
