"""Preflight the calendar's existing cross-day reviews without trial or label data."""

from collections import Counter
import json
import os

from morpheus.enterprise.batch import publish
from morpheus.enterprise.checkpoint import fingerprint
from morpheus.enterprise.identity import VALID_DAYS
from morpheus.enterprise.relations import ObservedRelations
from scripts.audit_entity_dependencies import (
    activity_key,
    identity,
    lines,
    public_activities,
    read_plan,
    require,
)
from scripts.replay_generation import digest
from .brief_pilot import HISTORY, ORG, OUT, PLANS, read
from .brief_report import combine, completed


def pairs(rows, scene):
    """Keep the calendar's entire review_of cohort, including missing evidence."""
    _, duties, needs = read_plan(rows, scene)
    result = {}
    for slot, items in needs.items():
        for n in items:
            if not n.get("review_of"):
                continue
            origin = tuple(n["review_of"])
            source = duties.get(origin)
            require(
                source
                and identity(source) == identity(n)
                and n["medium"] == source["medium"] == "recap"
                and n["dependency"] == "necessary"
                and 0 < n["ordinal"] - source["ordinal"] < VALID_DAYS["recap"]
                and origin[0] != slot[0]
                and slot not in result,
                "Invalid calendar review",
            )
            result[slot] = n
    return result


def observed(run, reviews):
    observer = ObservedRelations()
    publications = {}
    counts = Counter(
        planned=len(reviews),
        published=0,
        queried=0,
        returned=0,
        other_edition=0,
        both_records=0,
        different_versions=0,
    )
    pending = reviews.copy()
    for day, events in public_activities(run):
        key = activity_key(events[0]["trace"])
        edges = observer.observe(events)
        for e in edges:
            if e["evidence"] == "publication":
                publications[key, identity(e)] = e["event_ref"]
        n = pending.pop(key, None)
        if not n:
            continue
        require(
            day == n["ordinal"] and events[0]["time"] == n["time"], "Review time drift"
        )
        expected = publications.get((tuple(n["review_of"]), identity(n)))
        reads = [
            e
            for e in edges
            if e["evidence"] == "returned_record"
            and e["publication"]
            and identity(e) == identity(n)
        ]
        actual = next((e for e in reads if e["publication"] == expected), None)
        current = next(
            (
                e
                for e in edges
                if e["evidence"] == "live_read" and e["entity_id"] == n["resource"]
            ),
            None,
        )
        both = bool(actual and current)
        counts.update(
            published=bool(expected),
            queried=any(
                e["action"] == "call" and e["service"] == "recall_agent_memory"
                for e in events
            ),
            returned=bool(actual),
            other_edition=bool(reads and not actual),
            both_records=both,
            different_versions=both
            and actual["resource_revision"] != current["revision"],
        )
    require(not pending, "Missing reviews")
    return counts


def main():
    os.umask(0o077)
    companies = {}
    for scene in ORG:
        item = read(PLANS / "calendar-review.json")["full"][scene]
        plan = PLANS / item["dir"] / "entity_plan.jsonl"
        require(digest(plan) == item["entity_plan_digest"], "Changed business plan")
        full = pairs(lines(plan), scene)
        first_week = {k: v for k, v in full.items() if v["ordinal"] < 7}
        old = completed(HISTORY, scene)
        meta = read(old / "manifest.json")
        require(
            meta["entity_plan_digest"] == digest(old / "private/entity_plan.jsonl")
            and pairs(lines(old / "private/entity_plan.jsonl"), scene) == first_week,
            "Different historical review cohort",
        )
        companies[scene] = dict(
            plan_digest=item["entity_plan_digest"],
            review_digest=fingerprint(list(full.values())),
            historical_run=meta["run_id"],
            planned_50_days=len(full),
            historical_7_days=observed(old, first_week),
        )
    totals = dict(
        planned_50_days=sum(c["planned_50_days"] for c in companies.values()),
        historical_7_days=combine(c["historical_7_days"] for c in companies.values()),
    )
    publish(OUT / "business-reviews.json", dict(scenes=companies, totals=totals))
    print(json.dumps(totals, indent=2))


if __name__ == "__main__":
    main()
