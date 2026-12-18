"""Compare observable behavior across employees who edited the same value, offline.

Read every public day and W edit. The detector never reads this diagnostic.
No status annotations, incident labels, model calls, employee rankings or guesses.
"""

from bisect import bisect_left
from collections import Counter, defaultdict
import json
import os
from pathlib import Path
import re

from .dataset import Corpus, DATASET, OUT
from .observability import index_edits
from .observations import resources
from .peer_index import _edit_rows, _valid_key, _valid_time
from .public import ORGS, WINDOW, compact, file_hash, write
from .source_review import _COMPONENTS, _in_scope, _pair, _receipts

SIGNALS = ("reader_mentioned", "same_revision_read", "department_event")
DEFINITIONS = {
    "group": "One returned item, field and typed value with two or more distinct prior W editors of the same object, component and typed revision. Repeated edits by one employee count once per group.",
    "window": "Day of the read and preceding six workdays in that organization. Only task starts, reads, edits and department events strictly before the focal read minute count as editor context.",
    "identical_edit_activity": "All matching edit tasks in the group have byte-for-byte identical public activity text.",
    "editor_occurrences": "Sum of the number of distinct editors in each group. The same person can occur in other groups.",
    "reader_mentioned": "An editor's non-edit activity text contains the focal account as a complete identifier, case insensitive. This is not proof of communication.",
    "same_revision_read": "An editor also read the same public object and typed revision before the focal read. This need not be before the edit.",
    "department_event": "The editor has at least one independently recorded department event in the bounded task history.",
    "suffixes": "For each signal, groups_any and groups_one count groups with at least one and exactly one matching editor. The editors suffix counts matching editor occurrences.",
    "applied": "The returned field and typed value also appear in the effect of a later in-scope paired business call and successful receipt within the same task. This does not prove which write was used.",
    "development": "The fixed two-day demonstration accounts, including days with no group. No outcome or actor filter.",
    "limits": "These are observations only. No signal establishes intent, authorization, misconduct, employee responsibility or a performance ceiling.",
}


def _values(item, field):
    for data in (
        item,
        item.get("facts"),
        item.get("filing_rule"),
        item.get("summary_facts"),
    ):
        if isinstance(data, dict) and field in data:
            yield compact(data[field])


def _applied(task, position, user, item, field, value):
    events = task["events"]
    pair = _pair(events, position)
    if pair is None:
        return False
    refs = {e["ref"] for e in events}
    return any(
        field in effect
        and compact(effect[field]) == value
        and _in_scope(item, pair[1], user, effect, kind)
        for _, effect, kind in _receipts(events, position, refs)
    )


def _groups(day, task, index):
    """Do not use receipts or downstream events to decide membership."""
    ordinal = day["day"]
    for i, event in enumerate(task["events"]):
        component = _COMPONENTS.get(event["service"])
        if component is None or not _valid_time(event.get("time")):
            continue
        for obj, rev, item in resources(event):
            if not _valid_key(obj, rev):
                continue
            matches = defaultdict(list)
            for row in index.get((obj, component, rev), ()):
                if not (
                    max(0, ordinal - WINDOW + 1) <= row["day"]
                    and (row["day"], row["time"]) < (ordinal, event["time"])
                ):
                    continue
                field, value = row["field"], compact(row["value"])
                if value in _values(item, field):
                    matches[field, value].append(row)
            for (field, value), rows in matches.items():
                editors = {row["editor"] for row in rows}
                if len(editors) < 2:
                    continue
                yield dict(
                    user=day["user"],
                    day=ordinal,
                    time=event["time"],
                    ref=event["ref"],
                    obj=obj,
                    rev=rev,
                    editors=editors,
                    edits=[r["ref"] for r in rows],
                    applied=_applied(task, i, day["user"], item, field, value),
                )


def _between(rows, day, clock):
    start = bisect_left(rows, (max(0, day - WINDOW + 1),))
    end = bisect_left(rows, (day, clock))
    return rows[start:end]


def _describe(group, edit_text, activities, reads, department):
    """Only aggregate editor counts leave the local comparison."""
    day, clock = group["day"], group["time"]
    pattern = re.compile(r"(?<![\w-])" + re.escape(group["user"]) + r"(?![\w-])", re.I)
    signals = Counter()
    for user in group["editors"]:
        signals["reader_mentioned"] += any(
            pattern.search(text)
            for _, _, text in _between(activities[user], day, clock)
        )
        signals["same_revision_read"] += any(
            compact(rev) == compact(group["rev"])
            for _, _, rev in _between(reads[user, group["obj"]], day, clock)
        )
        signals["department_event"] += bool(_between(department[user], day, clock))
    stats = Counter(
        groups=1,
        editor_occurrences=len(group["editors"]),
        identical_edit_activity=int(len({edit_text[k] for k in group["edits"]}) == 1),
        applied=int(group["applied"]),
    )
    for key in SIGNALS:
        stats[key + "_editors"] = signals[key]
        stats[key + "_groups_any"] = int(signals[key] > 0)
        stats[key + "_groups_one"] = int(signals[key] == 1)
    return stats


def scan(db, development=()):
    writes = {}
    for ref, payload in db.con.execute("SELECT ref,content FROM edits"):
        row = json.loads(payload)
        if row["ref"] != ref or ref in writes or not _valid_time(row["time"]):
            raise ValueError("invalid public edit")
        writes[ref] = row
    index = index_edits(writes.values())
    edit_text, activities, reads, department = (
        {},
        defaultdict(list),
        defaultdict(list),
        defaultdict(list),
    )
    groups, days = [], set()
    attach = getattr(db, "attach", lambda d: d)
    for user, day, raw in db.con.execute("SELECT user,day,payload FROM days"):
        record = attach(json.loads(raw))
        if (user, day) in days or (record["user"], record["day"]) != (user, day):
            raise ValueError("bad public employee-day")
        days.add((user, day))
        for task in record["tasks"]:
            if not _valid_time(task["time"]):
                raise ValueError("invalid activity clock")
            for row in _edit_rows(db.org, record, task):
                ref = row["ref"]
                if ref in edit_text or compact(row) != compact(writes.get(ref)):
                    raise ValueError("invalid edit-to-task link")
                edit_text[ref] = task["activity"]
            if "edit" not in task:
                activities[user].append((day, task["time"], task["activity"]))
            for entry in task.get("business_events", []):
                if _valid_time(entry.get("time")):
                    department[user].append((day, max(task["time"], entry["time"])))
            for event in task["events"]:
                if event["action"] != "result" or not _valid_time(event.get("time")):
                    continue
                for obj, rev, _ in resources(event):
                    if _valid_key(obj, rev):
                        reads[user, obj].append(
                            (day, max(task["time"], event["time"]), rev)
                        )
            groups.extend(_groups(record, task, index))
    if edit_text.keys() != writes.keys() or len(days) != db.meta["counts"]["days"]:
        raise ValueError("incomplete public records")
    development = tuple(development)
    if not set(development) <= days:
        raise ValueError("missing fixed development day")
    for data in (activities, reads, department):
        for rows in data.values():
            rows.sort(key=lambda r: r[:2])  # typed revisions need not be comparable
    counts = Counter(
        groups=0, editor_occurrences=0, identical_edit_activity=0, applied=0
    )
    examples = {k: [] for k in development}
    for group in groups:
        stats = _describe(group, edit_text, activities, reads, department)
        counts.update(stats)
        key = group["user"], group["day"]
        if key in examples:
            examples[key].append(dict(read=group["ref"], **stats))
    return dict(
        public_sha256=db.meta["database"],
        employee_days=len(days),
        counts=dict(counts),
        development=[dict(day=k[1], examples=v) for k, v in sorted(examples.items())],
    )


def main():
    from .run import cohort

    os.umask(0o077)
    scenarios, overall = {}, Counter()
    for org in ORGS:
        db = Corpus(org)
        try:
            data = scan(
                db, cohort(db, True) if DATASET == "activity-actions-v3" else ()
            )
            scenarios[org] = data
            overall.update(data["counts"])
            print(org, data["counts"], flush=True)
        finally:
            db.con.close()
    target = OUT / "behavior-v6" / "ambiguity.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    write(
        target,
        dict(
            dataset=DATASET,
            kind="public same-value editor comparisons only",
            provider_calls=0,
            window_workdays=WINDOW,
            implementation=file_hash(Path(__file__)),
            definitions=DEFINITIONS,
            scenarios=scenarios,
            overall=dict(overall),
        ),
    )
    print(target, dict(overall))


if __name__ == "__main__":
    main()
