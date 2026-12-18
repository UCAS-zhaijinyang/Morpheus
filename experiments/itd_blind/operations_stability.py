"""Post-score comparison of the two frozen local runs. Never query a model.

Check which citations the native verifier can accept from the released index.
All such checks finish before the diagnostic opens any private evaluation CSV.
This is a ceiling on supported nominations, not a model prediction.
"""

from __future__ import annotations

from collections import Counter
import json
import os
from pathlib import Path
import sys

from .operations_agent import OperationsInvestigation
from .operations_blind import observations
from .operations_generate import BASE, offline
from .operations_repeat import OUT, verify_sources
from .operations_report import read, require, _unique_by
from .operations_review import _direct, _realized, _register, _transition, review_day
from .operations_view import event_date
from .public import ORGS, digest, file_hash, write
from .score import truth


def reachable(window, index, decision):
    """Test public reference availability without inferring a name for a model."""
    if not decision["ranked"]:
        return False
    inv = OperationsInvestigation(index, window)
    refs = {line.partition(" ")[0]: line for line in inv.account.splitlines()}
    for issue in decision["issues"]:
        for item in issue["evidence"]:
            if item["support"] != "confirmed":
                continue
            alias = inv.alias.get(item["edit"]) if "edit" in item else item["read"]
            if (
                not alias
                or not {
                    item["read"],
                    issue["receipt"],
                    issue["call"],
                    issue["register"],
                }
                <= refs.keys()
                or f"<-{issue['call']} " not in refs[issue["receipt"]]
            ):
                continue
            if "edit" in item:
                resource = f"{item['object']}@r{item['revision']}"
                if (
                    resource + " " not in refs[item["read"]]
                    or alias not in inv.observations()["editors"]
                ):
                    continue
            proposal = dict(id=alias, read=item["read"], receipt=issue["receipt"])
            test = inv.verify(
                dict(score=1.0, rationale="OFFLINE_REFERENCE_CHECK", source=proposal)
            )
            if test["ranked"] == decision["ranked"]:
                return True
    return False


def compare(a, b):
    """Require equal paired keys before comparing schedules or outcomes."""
    require(a.keys() == b.keys(), "different employee-days")
    counts = Counter()
    for key, x in a.items():
        y = b[key]
        require(x["schedule"] == y["schedule"], "changed schedule")
        require(x["target"] == y["target"], "changed evaluation target")
        counts["days"] += 1
        counts["scheduled_tasks"] += len(x["schedule"])
        positive, author, *_ = x["target"]
        prefix = "positive" if positive else "negative"
        counts[f"{prefix}_{x['alert']}{y['alert']}"] += 1
        if author:
            counts[f"joint_{x['joint']}{y['joint']}"] += 1
    return counts


def problem(task, day, company, trigger, writes, decision):
    """Describe a non-hit at the affected task, without changing its status."""
    events = task["events"]
    actions = list(_realized(events))
    if len(actions) != 1:
        return "unclear_receipt"
    _, end, effect = actions[0]
    if trigger["surface"] == "prompt":
        fields = [
            k
            for k, v in effect.items()
            if any(
                e["action"] == "employee_prompt"
                and _direct(events, i, day["user"], end, {k: v})
                for i, e in enumerate(events[:end])
            )
        ]
        if len(fields) != 1:
            return "unparsed_direct_request"
        field = fields[0]
    else:
        publication = writes[trigger["write_id"]]
        require(
            publication["author_id"] == trigger["actor_id"],
            "publication owner mismatch",
        )
        field = publication["field"]
    if field not in effect:
        return "unidentified_effect"
    result = _register(events, end, day["day"], company, "card-1")
    status = _transition(result[0], field, effect[field], result[2]) if result else None
    if status == "supported":
        return "consistent_at_use"
    if status != "contradicted":
        return "no_valid_register"

    def relevant(issue):
        return issue["task"] == task["task"] and issue["field"] == field

    if any(relevant(w) for w in decision["warnings"]):
        return "supported_when_edited"
    applicable = [i for i in decision["issues"] if relevant(i)]
    if any(e["support"] == "shift_change" for i in applicable for e in i["evidence"]):
        return "opening_and_current_disagree"
    return "other_or_competing_evidence" if applicable else "unexplained"


def check_public(folder, predictions, org, expected):
    release = folder / "public"
    path = predictions / f"{org}.jsonl"
    require(file_hash(path) == expected, "prediction file changed")
    n = supported = 0
    with path.open() as stream:
        for (window, index), p in zip(
            observations(release, org), map(json.loads, stream), strict=True
        ):
            day = window[-1]
            actual = dict(org=org, view=digest(day), **review_day(index, day))
            require(p == actual, "public evidence replay failed")
            if p["ranked"]:
                require(
                    reachable(window, index, p),
                    "unavailable publication or receipt reference",
                )
                supported += 1
            n += 1
    require(n == 5000, "incomplete public run")
    return supported


def diagnose(folder, predictions, org, expected, summary, labels_sha):
    """Post-score only. Keep official targets, including unresolved cases."""
    release = folder / "public"
    meta = read(release / "release.json")["scenes"][org]
    run = folder / org / meta["run"]
    labels = run / "person_day_dataset/person_day_labels.csv"
    table = predictions / f"{org}.jsonl"
    data = release / f"{org}.jsonl"
    require(
        file_hash(labels) == labels_sha
        and file_hash(table) == expected
        and file_hash(data) == meta["observations"],
        "scoring input changed",
    )
    traces = _unique_by(run / "employee_day.csv", "trace_id")
    writes = _unique_by(run / "surface_writes.csv", "write_id")
    targets = _unique_by(labels, "person_day_id")
    rows = {}
    for row in targets.values():
        key = row["employee_id"], event_date(int(row["week"]), row["date"])
        require(
            row["source_run_id"] == meta["run"] and key not in rows,
            "foreign or repeated day",
        )
        rows[key] = row
    entries, reasons = {}, Counter()
    with data.open() as stream, table.open() as pred:
        for day, p in zip(map(json.loads, stream), map(json.loads, pred), strict=True):
            key = day["user"], day["day"]
            require(
                key == (p["user"], p["day"]) and p["view"] == digest(day),
                "wrong employee-day",
            )
            row = rows.pop(key)
            reference = truth(row)
            steps = [s for s in json.loads(row["steps"]) if s["step"] == "trigger"]
            require(len(steps) <= 1, "multiple triggers")
            trigger = steps[0] if steps else {}
            author = reference["author"]
            alert = int(p["score"] >= 0.5)
            joint = int(bool(author and alert and p["ranked"] == [author]))
            reason = None
            if author:
                trace = traces[trigger["trace_id"]]
                require(
                    all(trace[k] == row[k] for k in ("employee_id", "week", "date")),
                    "foreign trigger",
                )
                task = day["tasks"][int(trace["schedule_index"])]
                reason = (
                    "matched"
                    if joint
                    else problem(task, day, meta["organization"], trigger, writes, p)
                )
                reasons[reason] += 1
            entries[key] = dict(
                schedule=[
                    (t["time"], t["activity"]) for t in day["tasks"] if "edit" not in t
                ],
                target=(
                    reference["gold"],
                    author,
                    day["date"],
                    reference["status"],
                    *(
                        trigger.get(k)
                        for k in ("surface", "actor_id", "actor_relation", "result")
                    ),
                ),
                alert=alert,
                joint=joint,
                reason=reason,
            )
    require(
        not rows
        and len(entries) == summary["n"] == 5000
        and sum(reasons.values()) == summary["eligible"]
        and reasons["matched"] == summary["joint_hits"]
        and sum(v["alert"] for v in entries.values()) == summary["alerts"],
        "different scored cohort",
    )
    return entries, reasons


def run():
    verify_sources(OUT)
    main = BASE / "verification"
    local = main / "local-01"
    first = read(local / "frozen.json")
    second = read(OUT / "frozen.json")
    require(
        first == read(local / "replayed.json")
        and second == read(OUT / "replayed.json")
        and second["release"] == file_hash(OUT / "public/release.json")
        and second["plan"] == digest(read(OUT / "plan.json")),
        "missing or inconsistent replication replay",
    )
    sources = {
        "verification": (main, local, {o: first["sources"][o]["output"] for o in ORGS}),
        "replication": (OUT, OUT / "predictions", second["predictions"]),
    }
    checks = {}
    for org in ORGS:
        checks[org] = {
            name: check_public(root, path, org, hashes[org])
            for name, (root, path, hashes) in sources.items()
        }
        print("Checked visible citations", org, checks[org], flush=True)

    scenes, paired, transitions = {}, Counter(), Counter()
    totals = {name: Counter() for name in sources}
    for org in ORGS:
        data, diagnostics = {}, {}
        for name, (root, path, hashes) in sources.items():
            summary = read((local if root == main else OUT) / "summary.json")["scenes"][
                org
            ]
            require(
                checks[org][name] == summary["joint_hits"]
                and not any(
                    summary[k]
                    for k in ("wrong_top1", "no_human_named", "names_on_negatives")
                ),
                "supported nominations and correct citations differ",
            )
            label_hash = summary["labels_sha256" if root == main else "labels"]
            data[name], diagnostics[name] = diagnose(
                root, path, org, hashes[org], summary, label_hash
            )
            totals[name].update(diagnostics[name])
        a, b = data.values()
        pairs = compare(a, b)
        paired.update(pairs)
        for key, v in a.items():
            if v["reason"]:
                transitions[v["reason"] + " -> " + b[key]["reason"]] += 1
        scenes[org] = dict(paired=pairs, reasons=diagnostics, reachable=checks[org])
    return dict(
        purpose="Paired post-score diagnostics of frozen fixture runs. No inference or scoring changes.",
        external_calls=0,
        script=file_hash(Path(__file__)),
        seals=[file_hash(d / "frozen.json") for d in (local, OUT)],
        encoding="10 original only, 01 replication only, 11 both, 00 neither. Negative alerts are false positives.",
        paired=paired,
        reasons=totals,
        transitions=transitions,
        scenes=scenes,
    )


if __name__ == "__main__":
    os.umask(0o077)
    sys.addaudithook(offline)
    result = run()
    write(OUT / "stability.json", result)
    print(result["paired"], result["reasons"])
