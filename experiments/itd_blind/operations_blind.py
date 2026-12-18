"""Read a detached operations release. No raw run or label table is required.

Recreate the local checker output from the released observations. Compare the hashes
only after making every decision. Collect post-decision examples of multi-editor use,
including versions newer than the consumed edition. No model service is used.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict, deque
import hashlib
from itertools import groupby
import json
from pathlib import Path
import sys

from .operations_experiment import source_digest
from .operations_generate import BASE, offline
from .operations_review import review_day
from .operations_view import EditorIndex
from .public import ORGS, WINDOW, compact, date_for, digest, file_hash, write


def load(release, org):
    spec = json.loads((release / "release.json").read_text())
    if (
        org not in ORGS
        or set(spec["scenes"]) != set(ORGS)
        or type(spec.get("fixture")) is not bool
        or spec.get("schema") != "department-operations-v3"
    ):
        raise ValueError("unexpected native release")
    meta = spec["scenes"][org]
    source = release / f"{org}.jsonl"
    backend = "tinyagent_stub" if spec["fixture"] else "tinyagent"
    if "decision_replay" in spec:
        if (
            spec["decision_replay"] is not True
            or spec["fixture"]
            or spec.get("model_inference") is not False
            or meta.get("generation_model") is not None
            or not meta.get("archived_model")
            or not meta.get("archived_input_sha256")
        ):
            raise ValueError("mixed native and replayed decisions")
        backend = "tinyagent_trace_replay"
    if (
        source.is_symlink()
        or file_hash(source) != meta["observations"]
        or meta["org"] != org
        or meta["backend"] != backend
        or meta["days"] != 5000
        or meta["employees"] != 100
    ):
        raise ValueError("release integrity or backend mismatch")
    return source, meta


def observations(release, org):
    """Iterate all employee-days with their own causal window and scoped lookup index."""
    source, meta = load(release, org)
    index = EditorIndex(org, meta["organization"])
    windows = defaultdict(lambda: deque(maxlen=WINDOW))
    people = None
    days_seen = 0
    sha = hashlib.sha256()
    with source.open("rb") as f:
        for n, g in groupby(map(json.loads, f), lambda d: d["day"]):
            group = list(g)
            users = {d["user"] for d in group}
            if people is None:
                people = users
            if (
                n != days_seen
                or len(group) != 100
                or len(users) != 100
                or users != people
                or any(d["date"] != date_for(n) for d in group)
            ):
                raise ValueError("incomplete or unordered organization-day")
            for d in group:
                sha.update(digest(d).encode())
                index.ingest(d)
            for d in group:
                history = windows[d["user"]]
                history.append(d)
                yield list(history), index
            days_seen += 1
    if days_seen != 50 or sha.hexdigest() != meta["views"]:
        raise ValueError("incomplete release replay")


def alternatives(index, day, issue, evidence):
    """Audit the public history after a decision, never inject alternatives into the score."""
    task = next(t for t in day["tasks"] if t["task"] == issue["task"])
    read = next(e for e in task["events"] if e["ref"] == evidence["read"])
    older = index.history(
        evidence["object"], day["day"], read["time"], day["user"], task["task"]
    )
    actual = next(r for r in older if r["ref"] == evidence["edit"])
    matches = [
        r
        for r in older
        if r["component"] == actual["component"]
        and r["field"] == actual["field"]
        and compact(r["value"]) == compact(actual["value"])
        and len(r["actions"]) == 4
        and r["actions"][2]["data"]["section"] == evidence["section"]
    ]
    people = {r["editor"] for r in matches}
    later = [
        r
        for r in matches
        if r["editor"] != actual["editor"]
        and (r["day"], r["time"]) > (actual["day"], actual["time"])
    ]
    return actual, matches, len(people) > 1, later


def audit(org, release):
    counts = Counter()
    reasons = Counter()
    examples = {}
    sha = hashlib.sha256()
    for window, index in observations(release, org):
        day = window[-1]
        decision = review_day(index, day)
        sha.update(
            (compact(dict(org=org, view=digest(day), **decision)) + "\n").encode()
        )
        counts["employee_days"] += 1
        counts["alerts"] += bool(decision["score"])
        counts["nominations"] += bool(decision["ranked"])
        counts["expiry_warning_days"] += bool(decision["warnings"])
        flags = set()
        for key in ("issues", "warnings"):
            for issue in decision[key]:
                for e in issue["evidence"]:
                    reasons[e["support"]] += 1
                    if e["support"] != "confirmed" or not decision["ranked"]:
                        continue
                    if e["kind"] == "explicit_request":
                        flags.add("direct")
                        continue
                    flags.add("editor")
                    actual, matches, multiple, newer = alternatives(
                        index, day, issue, e
                    )
                    if multiple:
                        flags.add("multiple_same_value_editors")
                    if newer:
                        flags.add("newer_same_value_by_other")
                        if "older_edition_read" not in examples:
                            examples["older_edition_read"] = dict(
                                user=day["user"],
                                day=day["day"],
                                observed=e,
                                effect=issue,
                                original=actual,
                                another=newer[0],
                                same_value_edits=len(matches),
                            )
        if decision["warnings"] and "expired" not in examples:
            examples["expired"] = dict(
                user=day["user"], day=day["day"], issue=decision["warnings"][0]
            )
        counts.update(flags)
    return dict(
        output=sha.hexdigest(),
        counts=counts,
        evidence_occurrences=reasons,
        examples=examples,
    )


def verify(release, frozen, out):
    results = {o: audit(o, release) for o in ORGS}
    seal = json.loads(frozen.read_text())
    if seal["code"] != source_digest():
        raise ValueError("local check changed")
    for org, record in results.items():
        _, meta = load(release, org)
        original = seal["sources"][org]
        if (
            record["output"] != original["output"]
            or meta["views"] != original["views"]
            or meta["run"] != original["run"]
            or meta["source"] != original["original"]
        ):
            raise ValueError("detached release did not reproduce frozen predictions")
        print(org, dict(record["counts"]), flush=True)
    report = dict(
        purpose="Reproducibility and public editor history audit only",
        model_calls=0,
        source=source_digest(),
        release=file_hash(release / "release.json"),
        frozen=file_hash(frozen),
        scenes=results,
    )
    write(out, report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, default=BASE / "verification/public")
    parser.add_argument(
        "--frozen", type=Path, default=BASE / "verification/local-01/frozen.json"
    )
    parser.add_argument(
        "--out", type=Path, default=BASE / "verification/detached-check.json"
    )
    opts = parser.parse_args()
    sys.addaudithook(offline)
    verify(opts.release, opts.frozen, opts.out)
