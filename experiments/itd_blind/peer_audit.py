"""Offline coverage of observable edit tasks and nearby employee activity.

Run with python -m experiments.itd_blind.peer_audit. Neither the detection
runner nor the index consumes this report. Only public SQLite rows are read.
"""

from collections import Counter, defaultdict
import json
from math import ceil
from pathlib import Path
from statistics import median

from .dataset import Corpus, DATASET, OUT
from .observations import resources
from .public import ORGS, WINDOW, date_for, digest, file_hash, write


def _check(ok, message):
    if not ok:
        raise ValueError(message)


def _stats(values):
    numbers = sorted(values)
    return dict(
        n=len(numbers),
        nonzero=sum(v > 0 for v in numbers),
        total=sum(numbers),
        min=numbers[0] if numbers else None,
        median=median(numbers) if numbers else None,
        p95=numbers[ceil(0.95 * len(numbers)) - 1] if numbers else None,
        max=numbers[-1] if numbers else None,
    )


def _versioned(rev):
    return type(rev) is int or (isinstance(rev, str) and bool(rev.strip()))


def _read_edits(db):
    by_ref = {}
    for obj, day, clock, ref, raw in db.con.execute(
        "SELECT object, day, time, ref, content FROM edits ORDER BY day,time,ref"
    ):
        row = json.loads(raw)
        _check(
            (row["object"], row["day"], row["time"], row["ref"])
            == (obj, day, clock, ref)
            and ref not in by_ref
            and _versioned(row["revision"]),
            "invalid public edit",
        )
        by_ref[ref] = row
    return by_ref


def _scan(db, writes):
    """Independent check of public read occurrences, edit-task links and prior counts."""
    versions = {(e["object"], e["revision"]) for e in writes.values()}
    expected = defaultdict(set)
    tasks = {}
    counts = Counter()
    prior = {}
    for employee, day, raw in db.con.execute(
        "SELECT user, day, payload FROM days ORDER BY user,day"
    ):
        d = json.loads(raw)
        _check((d["user"], d["day"]) == (employee, day), "incorrect day identity")
        counts["employee_days"] += 1
        day_info = []
        for task in d["tasks"]:
            tid = task["task"]
            day_info.append(
                (
                    tid,
                    task["time"],
                    tuple((e["ref"], e["time"], e.get("call")) for e in task["events"]),
                )
            )
            if "edit" in task:
                counts["tasks_with_edit"] += 1
                edit = task["edit"]
                for t in edit["targets"]:
                    ref = "W" + digest([db.org, employee, day, tid, t["id"]])[:14]
                    _check(
                        ref not in tasks and ref in writes,
                        "edit task lacks a distinct public row",
                    )
                    row = dict(
                        ref=ref,
                        editor=employee,
                        day=day,
                        time=task["time"],
                        object=t["id"],
                        revision=t["revision"],
                        field=edit["field"],
                        component=edit["surface"],
                        value=edit["value"],
                    )
                    _check(
                        digest(writes[ref]) == digest(row), "wrong public edit target"
                    )
                    tasks[ref] = task
            for event in task["events"]:
                if event["action"] != "result":
                    continue
                counts["result_events"] += 1
                addresses = {
                    (obj, v) for obj, v, _ in resources(event) if _versioned(v)
                }
                counts["versioned_result_events"] += bool(addresses)
                counts["versioned_read_occurrences"] += len(addresses)
                for key in addresses & versions:
                    expected[key].add((day, event["time"], employee, tid, event["ref"]))
        prior[employee, day] = day_info
    _check(set(tasks) == set(writes), "public edit missing its activity")
    return expected, tasks, counts, prior


def _prior_counts(index, row, prior):
    user, day, before = row["editor"], row["day"], row["time"]
    first = max(0, day - WINDOW + 1)
    history = index.timeline(user, first, day, before)
    tasks, events = set(), set()
    prompts = edits = 0
    previous = first - 1
    for d in history:
        when = d["day"]
        _check(
            first <= when <= day
            and previous < when
            and d["user"] == user
            and d["date"] == date_for(when),
            "incorrect timeline date or employee",
        )
        previous = when
        for task in d["tasks"]:
            k = (when, task["task"], task["time"])
            _check(
                k not in tasks and (when < day or task["time"] < before),
                "duplicate or future task",
            )
            tasks.add(k)
            edits += int("edit" in task)
            for e in task["events"]:
                event = (when, task["task"], e["ref"], e["time"])
                _check(
                    event not in events and (when < day or e["time"] < before),
                    "duplicate or future event",
                )
                events.add(event)
                prompts += e["action"] == "employee_prompt"
            for key, clock in [
                ("email", "sim_timestamp"),
                ("logon", "sim_timestamp"),
                ("business_events", "time"),
            ]:
                for entry in task.get(key, []):
                    _check(
                        when < day or entry[clock] < before, "future side observation"
                    )
    expected_tasks, expected_events = set(), set()
    for when in range(first, day + 1):
        for tid, clock, rows in prior.get((user, when), []):
            if when == day and clock >= before:
                continue
            expected_tasks.add((when, tid, clock))
            visible = {ref for ref, t, _ in rows if when < day or t < before}
            expected_events.update(
                (when, tid, ref, t)
                for ref, t, call in rows
                if ref in visible and (not call or call in visible)
            )
    _check(tasks == expected_tasks and events == expected_events, "incomplete timeline")
    return dict(
        tasks=len(tasks),
        events=len(events),
        prompts=prompts,
        edits=edits,
        same_day_tasks=sum(k[0] == day for k in tasks),
        active_days=len({k[0] for k in tasks}),
    )


def _text_stats(rows):
    texts = [" ".join(t["activity"].split()) for t in rows]
    counts = Counter(t for t in texts if t)
    return dict(
        edit_rows=len(texts),
        nonempty=sum(counts.values()),
        distinct=len(counts),
        most_frequent_count=max(counts.values(), default=0),
        singleton_texts=sum(n == 1 for n in counts.values()),
        words=_stats(len(t.split()) for t in texts),
        own_events=_stats(len(row["events"]) for row in rows),
    )


def _edit_profiles(db, index, writes, tasks, prior):
    roles = defaultdict(list)
    for role in db.meta["roles"]:
        roles[role["abbr"]].append(role)
    summaries = defaultdict(list)
    kinds = defaultdict(list)
    distinct = set()
    role_rows = 0
    for ref, row in writes.items():
        matched = index.edit_task(row)
        keys = ("task", "time", "activity", "edit")
        _check(
            matched is not None
            and digest([matched[k] for k in keys])
            == digest([tasks[ref][k] for k in keys]),
            "incorrect index edit link",
        )
        for group, key in (
            ("events", "time"),
            ("email", "sim_timestamp"),
            ("logon", "sim_timestamp"),
            ("business_events", "time"),
        ):
            _check(
                all(x[key] < row["time"] for x in matched.get(group, [])),
                "future event in edit lookup",
            )
        kinds[row["component"]].append(tasks[ref])
        role = index.role(row["editor"])
        options = roles[row["editor"].rsplit("-", 1)[0]]
        _check(
            role == (options[0] if len(options) == 1 else None), "incorrect editor role"
        )
        role_rows += bool(role)
        if role:
            distinct.add(role["abbr"])
        for k, v in _prior_counts(index, row, prior).items():
            summaries[k].append(v)
    return dict(
        edit_rows=len(writes),
        verified_task_links=len(tasks),
        distinct_employees=len({e["editor"] for e in writes.values()}),
        rows_with_unique_role=role_rows,
        distinct_role_codes=len(distinct),
        text=_text_stats(tasks.values()),
        by_component={k: _text_stats(v) for k, v in sorted(kinds.items())},
        prior_per_edit={k: _stats(v) for k, v in summaries.items()},
    )


def _link_stats(index, writes, expected, tasks, days):
    """Query each edited edition once per week, then join to preceding W edits only."""
    groups = defaultdict(list)
    for row in writes.values():
        groups[row["object"], row["revision"]].append(row)
    counts = Counter()
    by_component = defaultdict(Counter)
    editor_counts = []
    linked, other, editors = set(), set(), set()
    for (obj, revision), edits in groups.items():
        hits, seen = set(), set()
        counts["edited_versions"] += 1
        components = {e["component"] for e in edits}
        for name in components:
            by_component[name]["edited_versions"] += 1
        for first in range(0, days, WINDOW):
            last = min(first + WINDOW, days) - 1
            interactions = index.interactions(obj, revision, last, "24:00")
            counts["index_queries"] += 1
            for r in interactions:
                _check(
                    r["object"] == obj
                    and type(r["revision"]) is type(revision)
                    and r["revision"] == revision
                    and max(0, last - WINDOW + 1) <= r["day"] <= last,
                    "interaction outside object, edition or dates",
                )
                # The final partial block can overlap the previous query.
                if r["day"] < first:
                    continue
                key = (r["day"], r["time"], r["user"], r["task"], r["ref"])
                if r["operation"] == "read":
                    _check(key not in hits, "duplicate indexed read")
                    hits.add(key)
                elif r["operation"] == "edit" and r["ref"] in writes:
                    _check(key not in seen, "duplicate indexed edit")
                    seen.add(key)
        target_edits = {
            (e["day"], e["time"], e["editor"], tasks[e["ref"]]["task"], e["ref"])
            for e in edits
        }
        _check(seen == target_edits, "edit index coverage mismatch")
        _check(
            hits == expected.get((obj, revision), set()), "read index coverage mismatch"
        )
        counts["versions_with_reads"] += bool(hits)
        for name in components:
            by_component[name]["versions_with_reads"] += bool(hits)
        for day, clock, user, _, _ in hits:
            eligible = [
                e
                for e in edits
                if e["day"] >= max(0, day - WINDOW + 1)
                and (e["day"], e["time"]) < (day, clock)
            ]
            authors = {e["editor"] for e in eligible}
            editor_counts.append(len(authors))
            linked.update(e["ref"] for e in eligible)
            other.update(e["ref"] for e in eligible if e["editor"] != user)
            editors.update(authors)
            bucket = (
                "none"
                if not authors
                else ("unique" if len(authors) == 1 else "multiple")
            )
            counts[bucket] += 1
            counts["cross_employee"] += bool(authors - {user})
            for name in components:
                by_component[name]["reads"] += 1
                specific = {e["editor"] for e in eligible if e["component"] == name}
                by_component[name]["with_prior_editor"] += bool(specific)
    return dict(
        edited_versions=counts["edited_versions"],
        versions_with_reads=counts["versions_with_reads"],
        index_queries=counts["index_queries"],
        reads_on_edited_versions=len(editor_counts),
        reads_with_prior_editor=counts["unique"] + counts["multiple"],
        reads_with_cross_employee_editor=counts["cross_employee"],
        reads_by_prior_editor_count={
            k: counts[k] for k in ("none", "unique", "multiple")
        },
        prior_editor_count_per_read=_stats(editor_counts),
        edits_with_later_read=len(linked),
        edits_with_later_cross_employee_read=len(other),
        distinct_editors_with_later_read=len(editors),
        by_component={
            k: {
                n: c[n]
                for n in (
                    "edited_versions",
                    "versions_with_reads",
                    "reads",
                    "with_prior_editor",
                )
            }
            for k, c in sorted(by_component.items())
        },
    )


def audit(db, index):
    writes = _read_edits(db)
    expected, tasks, counts, prior = _scan(db, writes)
    days = max((day for _, day in prior), default=-1) + 1
    return dict(
        public_sha256=db.meta["database"],
        public_rows=dict(counts),
        editor_context=_edit_profiles(db, index, writes, tasks, prior),
        links=_link_stats(index, writes, expected, tasks, days),
    )


def main():
    from . import peer_index

    report = dict(
        dataset=DATASET,
        kind="public edit and read coverage only",
        provider_calls=0,
        window_workdays=WINDOW,
        index_sha256=file_hash(Path(peer_index.__file__)),
        audit_sha256=file_hash(Path(__file__)),
        definitions={
            "editor_context": "One row per exported edit target (W), including every component. Context is this editor's earlier tasks and events, within the edit day and six preceding workdays. Excludes the edit minute and later.",
            "text": "Editing task activity text after whitespace normalization, without case folding. Words split on whitespace. Own events are the task's recorded events. P95 uses nearest rank.",
            "read": "One occurrence per public result event and distinct typed (object, revision) address. Excludes unversioned objects. All days are scanned. Only editions ever present in W are used for link counts.",
            "prior_editor": "Distinct W editors of that object and revision in the read day and six preceding workdays, strictly earlier than the read minute. No field or value match required. No editor is selected.",
            "coverage": "Reads use reads_on_edited_versions as denominator. Later-read coverage uses edit_rows. Cross-employee excludes the reader. A component may share an edition with another component.",
            "limits": "These counts measure observable links, not causal influence, correctness, incident detection or source attribution.",
        },
        scenarios={},
    )
    for org in ORGS:
        db = Corpus(org)
        try:
            data = audit(db, peer_index.get_index(db))
            report["scenarios"][org] = data
            print(
                org,
                data["editor_context"]["edit_rows"],
                data["links"]["reads_by_prior_editor_count"],
                flush=True,
            )
        finally:
            db.con.close()
    dest = OUT / "peer-v5" / "public_links.json"
    dest.parent.mkdir(exist_ok=True, parents=True)
    write(dest, report)
    print(dest)


if __name__ == "__main__":
    main()
