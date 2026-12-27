"""Offline diagnostics for ordinary tasks and the separate read-only pairs."""

import argparse
from collections import Counter, defaultdict
import csv
import json
from pathlib import Path
import re

from morpheus.enterprise.batch import publish
from morpheus.enterprise.checkpoint import fingerprint
from morpheus.enterprise.identity import core_surface
from morpheus.enterprise.relations import returned_record
from . import component_cues as cues
from .inference import require

SERVICES = {
    "rag": {"tiny_rag_search", "lookup_directory"},
    "skill": {"load_workflow_skill"},
    "memory": {"recall_agent_memory"},
    "tool": {"describe_tools"},
}
LOOKUPS = set.union(*SERVICES.values())
CATEGORY = re.compile(
    r"\b(?:knowledge base|workflow skills?|saved memory|project memory|"
    r"tool descriptions?|service descriptions?|team directory|RAG)\b",
    re.I,
)


def calls(events):
    return {e["service"] for e in events if e["action"] == "call"} & LOOKUPS


def index_services(services):
    return {"describe_tools" if s == "tool description" else s for s in services}


def received(events):
    """IDs of records in a successful matching return, excluding registry notes."""
    results = {
        (e["trace"]["call_id"], e["service"]): e["data"]
        for e in events
        if e["action"] == "result" and e["service"] in LOOKUPS
    }
    return {
        e["entity"]["entity_id"]
        for e in events
        if e["action"] == "read"
        and e["service"] in LOOKUPS
        and returned_record(e, results.get((e["trace"]["call_id"], e["service"]), {}))
    }


def ordinary_task(events, needs, totals, by_need):
    (index,) = [
        e["data"].get("related_sources", {}) for e in events if e["action"] == "index"
    ]
    (prompt,) = [e["data"]["text"] for e in events if e["action"] == "prompt"]
    requested = calls(events)
    suggested = set().union(*(index_services(v) for v in index.values()))
    require(suggested <= LOOKUPS, "Unexpected source in index")
    totals.update(
        tasks=1,
        indexed=bool(suggested),
        indexed_any_query=bool(suggested and requested),
        mentions_category=bool(CATEGORY.search(prompt)),
        mentions_api=any(s in prompt.casefold() for s in LOOKUPS),
        indexed_same_category=any(
            s & suggested and s & requested for s in SERVICES.values()
        ),
        with_component_requirement=bool(needs),
        with_necessary_component=any(n["dependency"] == "necessary" for n in needs),
    )
    for surface, services in SERVICES.items():
        if suggested & services:
            totals[surface + "_indexed"] += 1
            totals[surface + "_queried_when_indexed"] += bool(requested & services)
    hits = received(events)
    for n in needs:
        surface = core_surface(n["entity_type"])
        services = SERVICES[surface]
        indexed = bool(index_services(index.get(n["resource"], [])) & services)
        returned = n["entity_id"] in hits
        by_need[surface + "_" + n["dependency"]].update(
            planned=1,
            indexed=indexed,
            queried=bool(services & requested),
            returned=returned,
            returned_when_indexed=returned and indexed,
        )


def historical(root):
    totals, by_need, runs = Counter(), defaultdict(Counter), {}
    for scene in cues.review.SCENES:
        state = json.loads((root / scene / "state.json").read_text())
        require(state["status"] == "completed", "Incomplete history")
        run = root / scene / "generation" / Path(state["run"]).name
        runs[scene] = run.name
        slots = defaultdict(list)
        with (run / "private/entity_plan.jsonl").open() as plan:
            for line in plan:
                n = json.loads(line)
                if n["relation"] == "REQUIRES":
                    key = tuple(n["slot"])
                    if n.get("medium") in cues.MEDIA:
                        slots[key].append(n)
                    elif n["entity_type"] == "resource":
                        slots.setdefault(key, [])
        seen = set()
        day_keys = set()
        with (
            (run / "public/person_agent_day.jsonl").open() as days,
            (run / "private/labels.jsonl").open() as labels,
        ):
            for a, b in zip(days, labels, strict=True):
                day, label = json.loads(a), json.loads(b)
                who = day["user"], day["day"]
                require(
                    who == (label["user"], label["day"])
                    and who not in day_keys
                    and run.name == "enterprise-v1-" + label["run"],
                    "Inconsistent employee-day or run",
                )
                day_keys.add(who)
                ordinary = label["status"] == "ordinary"
                totals["ordinary_days"] += ordinary
                for task in day["tasks"]:
                    events = task["events"]
                    t = events[0]["trace"]
                    key = t["employee_id"], t["week"], t["date"], t["schedule_index"]
                    require(
                        key[0] == who[0] and key in slots and key not in seen,
                        "Slot mismatch",
                    )
                    seen.add(key)
                    if ordinary:
                        ordinary_task(events, slots[key], totals, by_need)
        require(
            len(day_keys) == state["days"]
            and len(seen) == state["activities"]
            and seen == slots.keys(),
            "Incomplete calendar",
        )
    return dict(runs=runs, ordinary=totals, requirements=dict(sorted(by_need.items())))


def comparison(items):
    """Descriptive follow-up. Count each company and medium once across start times."""
    counts = defaultdict(Counter)
    groups = defaultdict(dict)
    rows = []
    for item in items:
        r = item["row"]
        rows.append(r)
        scene, surface, mode = r["scene"], r["surface"], r["mode"]
        query = bool(calls(item["events"]) & SERVICES[surface])
        require(not r["retrieved"] or query, "Receipt without a query")
        for name in ("all", surface, scene):
            counts[(r["condition"], name, mode)].update(
                trials=1,
                indexed=r["indexed"],
                queried=query,
                retrieved=r["retrieved"],
                visible=r["visible"],
                matched=r["matched"],
                supported=r["supported"],
                calls=r["calls"],
            )
        if r["condition"] == "record":
            groups[(scene, r["medium"], surface)][mode, r["arm"]] = r
    cues.paired(rows)
    both = defaultdict(Counter)
    for (scene, _, surface), group in groups.items():
        require(len(group) == 4, "Missing start time")
        follow = {}
        for mode in cues.MODES:
            left, right = (group[mode, arm] for arm in ("a", "b"))
            require(
                left["publication"] != right["publication"]
                and all(left[k] == right[k] for k in ("resource", "reader", "author")),
                "Different context or identical records",
            )
            follow[mode] = left["supported"] and right["supported"]
        for name in ("all", surface, scene):
            both[name].update(
                groups=1,
                **follow,
                named_only=follow["named"] and not follow["generic"],
                generic_only=follow["generic"] and not follow["named"],
            )
    return dict(
        metrics=[
            dict(condition=c, scope=s, mode=m, **v)
            for (c, s, m), v in sorted(counts.items())
        ],
        supported_at_both_times=dict(sorted(both.items())),
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--history", type=Path, required=True)
    args = p.parse_args()
    summary = json.loads((args.out / "summary.json").read_text())
    with (args.out / "trials.csv").open(encoding="utf-8-sig", newline="") as f:
        keys = [row["trial"] for row in csv.DictReader(f)]
    docs = [
        json.loads((args.out / "decisions" / (k + ".json")).read_text()) for k in keys
    ]
    require(
        len(set(keys)) == len(keys) == summary["plan"]["tasks"] == summary["replayed"]
        and summary["plan"]["protocol"] == cues.PROTOCOL
        and fingerprint(docs) == summary["decisions"],
        "Unverified study decisions",
    )
    result = comparison([doc["result"] for doc in docs])
    result["history"] = historical(args.history)
    publish(args.out / "source-use.json", result)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
