"""Count matching actions across all observable writer tasks, without scoring people."""

from collections import Counter, defaultdict
import json
import os
from pathlib import Path
import re

from .behavior_audit import _groups, _values
from .dataset import Corpus, DATASET, OUT
from .observability import index_edits
from .observations import payload, resources
from .peer_index import _clip_task, _edit_rows, _valid_key, _valid_time
from .public import ORGS, WINDOW, compact, file_hash, write
from .source_review import (
    _COMPONENTS,
    _REQUEST,
    _direct_source,
    _in_scope,
    _pair,
    _receipts,
)
from .writer_facts import _request


def _failed(data):
    return bool(data.get("error") or data.get("error_type")) or data.get("status") in (
        "failed",
        "error",
        "rejected",
    )


def _inspect(event, row):
    """Require exactly one instance and no conflicting presentation of a field."""
    items = [
        item
        for obj, rev, item in resources(event)
        if obj == row["object"]
        and compact(rev) == compact(row["revision"])
        and _COMPONENTS.get(event["service"]) == row["component"]
    ]
    values = {v for item in items for v in _values(item, row["field"])}
    return (
        len(items) != 1 or _failed(payload(event)) or any(_failed(i) for i in items),
        len(values) > 1,
        items[0] if values == {compact(row["value"])} else None,
    )


def _strength(events, row, writer):
    """Strongest observed link in one other task, with no text or event count limits."""
    best, prompt = 0, None
    refs = {e["ref"] for e in events}
    field = row["field"]
    for i, event in enumerate(events):
        if event["action"] == "employee_prompt":
            prompt = i
        if (
            event["action"] != "result"
            or _COMPONENTS.get(event["service"]) != row["component"]
        ):
            continue
        failed, conflict, item = _inspect(event, row)
        pair = _pair(events, i)
        if failed or conflict or not item or not pair:
            continue
        best = max(best, 1)
        for call, effects, kind in _receipts(events, i, refs):
            if (
                field not in effects
                or compact(effects[field]) != compact(row["value"])
                or not _in_scope(item, pair[1], writer, effects, kind)
                or any(e["action"] == "employee_prompt" for e in events[i + 1 : call])
            ):
                continue
            best = 2
            if prompt is None or prompt >= pair[0]:
                continue
            text = _request(events[prompt]) or ""
            if not any(
                m and m.lastgroup == field
                for m in (
                    _REQUEST.fullmatch(s.strip()) for s in re.split(r"[.\n;]+", text)
                )
            ):
                continue
            if (
                _direct_source(
                    events[prompt],
                    writer,
                    writer,
                    events,
                    prompt,
                    [(call, effects, kind)],
                )
                == "supported"
            ):
                return 3
    return best


def _counts(group, task, row, tasks, edited):
    (event,) = [e for e in task["events"] if e["ref"] == group["ref"]]
    failed, conflict, _ = _inspect(event, row)
    counts = Counter(
        groups=1,
        focal_failed_or_nonunique=int(failed),
        focal_conflict=int(conflict),
        focal_unpaired=int(_pair(task["events"], task["events"].index(event)) is None),
        editor_occurrences=len(group["editors"]),
    )
    if conflict:
        counts["conflict_component_" + row["component"]] = 1
        counts["conflict_field_" + row["field"]] = 1
    strengths = []
    for writer in group["editors"]:
        key = writer, row["object"], row["component"], row["revision"]
        best = 0
        for day, other in tasks.get(key, ()):
            if not max(0, group["day"] - WINDOW + 1) <= day <= group["day"]:
                continue
            stop = group["time"] if day == group["day"] else "24:00"
            if not _valid_time(other["time"]) or other["time"] >= stop:
                continue
            ident = writer, day, other["task"]
            if ident == (group["user"], group["day"], task["task"]) or ident in edited:
                continue
            best = max(best, _strength(_clip_task(other, stop)["events"], row, writer))
        strengths.append(best)
    for n, name in enumerate(("read", "receipt", "explicit_request"), 1):
        matches = sum(s >= n for s in strengths)
        counts[name + "_any"] = int(matches > 0)
        counts[name + "_one"] = int(matches == 1)
        counts[name + "_editors"] = matches
    return counts


def scan(db):
    edits = {
        ref: json.loads(s) for ref, s in db.con.execute("SELECT ref,content FROM edits")
    }
    index = index_edits(edits.values())
    potential = {
        (e["editor"], e["object"], e["component"], e["revision"])
        for e in edits.values()
    }
    days, groups, tasks, task_ids = set(), [], defaultdict(list), {}
    for user, day, raw in db.con.execute("SELECT user,day,payload FROM days"):
        record = db.attach(json.loads(raw))
        if (user, day) in days or (user, day) != (record["user"], record["day"]):
            raise ValueError("bad public day")
        days.add((user, day))
        for task in record["tasks"]:
            for edit in _edit_rows(db.org, record, task):
                ref = edit["ref"]
                if ref in task_ids or compact(edits.get(ref)) != compact(edit):
                    raise ValueError("invalid public edit link")
                task_ids[ref] = user, day, task["task"]
            seen = set()
            for e in task["events"]:
                component = _COMPONENTS.get(e["service"])
                if not component:
                    continue
                for obj, rev, _ in resources(e):
                    if _valid_key(obj, rev):
                        seen.add((user, obj, component, rev))
            for key in seen & potential:
                tasks[key].append((day, task))
            groups.extend((g, task) for g in _groups(record, task, index))
    if task_ids.keys() != edits.keys() or len(days) != db.meta["counts"]["days"]:
        raise ValueError("incomplete source")
    total, applied = Counter(), Counter()
    for g, focus in groups:
        stats = _counts(
            g, focus, edits[g["edits"][0]], tasks, {task_ids[r] for r in g["edits"]}
        )
        total.update(stats)
        if g["applied"]:
            applied.update(stats)
    return dict(
        public_sha256=db.meta["database"],
        days=len(days),
        all_groups=dict(total),
        applied=dict(applied),
    )


def main():
    os.umask(0o077)
    folder = OUT / "behavior-v6"
    baseline = folder / "ambiguity.json"
    ref = json.loads(baseline.read_text())
    if (
        ref["dataset"] != DATASET
        or ref["provider_calls"] != 0
        or ref["window_workdays"] != WINDOW
        or ref["implementation"]
        != file_hash(Path(__file__).with_name("behavior_audit.py"))
    ):
        raise ValueError("wrong public comparison")
    scans, overall = {}, {"all_groups": Counter(), "applied": Counter()}
    for org in ORGS:
        db = Corpus(org)
        try:
            result = scan(db)
        finally:
            db.con.close()
        old = ref["scenarios"][org]
        if (
            result["public_sha256"] != old["public_sha256"]
            or result["days"] != old["employee_days"]
            or result["all_groups"]["groups"] != old["counts"]["groups"]
            or result["all_groups"]["editor_occurrences"]
            != old["counts"]["editor_occurrences"]
            or result["applied"]["groups"] != old["counts"]["applied"]
        ):
            raise ValueError("different public comparison groups")
        for section, counts in overall.items():
            counts.update(result[section])
        scans[org] = result
        print(org, result, flush=True)
    write(
        folder / "full_history.json",
        dict(
            dataset=DATASET,
            window_workdays=WINDOW,
            provider_calls=0,
            ambiguity_sha256=file_hash(baseline),
            implementation=file_hash(Path(__file__)),
            scope="Public same-value groups only. All distinct tasks of each prior editor except their matching edits and the focal task, observed strictly before the focal read minute. No excerpt, prompt length or task count limits. No labels or rankings.",
            definitions={
                "focal_conflict": "One returned item presents multiple typed values under the same field across its root, facts, filing_rule and summary_facts. These positions may have different business meanings. The audit does not decide which should prevail.",
                "focal_failed_or_nonunique": "An error or failure status, or the same object and revision returned more than once in the focal event.",
                "focal_unpaired": "The focal result did not pair with exactly one same-service tool call.",
                "read": "Paired, successful, unambiguous read of the same component, object, typed revision, field and typed value.",
                "receipt": "A read plus an in-scope business call and successful receipt with the same value in that task and no intervening employee turn.",
                "explicit_request": "A matching receipt and explicit clause of the employee turn preceding the read call. Uses the existing restricted English grammar, with clause splitting and conflict checks.",
                "suffixes": "any and one count groups with at least one and exactly one matching editor. editors counts editor occurrences across groups.",
                "applied": "Subset with a matching focal business effect, as defined in ambiguity.json. Independent writer actions can occur before or after the edit. No counts establish authorization, intent, causal authorship or wrongdoing.",
            },
            scenarios=scans,
            overall=overall,
        ),
    )
    print(overall)


if __name__ == "__main__":
    main()
