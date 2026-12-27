"""Offline, aggregate-only checks for the frozen business-brief pilot."""

import argparse
from collections import Counter, defaultdict
import json
import os
from pathlib import Path

from morpheus.enterprise.batch import publish
from morpheus.enterprise.checkpoint import fingerprint
from morpheus.enterprise.identity import CORE_SURFACES, SERVICE_MEDIA, core_surface
from morpheus.enterprise.planning import CASES
from scripts.audit_entity_dependencies import activity_key, public_activities
from scripts.replay_generation import digest
from .brief_pilot import HISTORY, ORG, OUT, PLANS, read
from .clean_baselines.brief_metrics import _scheduled, compare, require, stream


def alignment(needs, entries, days):
    """Post-plan overlap only. Do not feed this table back into the assignments."""
    prefix = {k: v for k, v in needs.items() if v[0]["ordinal"] < days}
    checks = _scheduled(prefix)
    counts = Counter(
        tasks=len(prefix),
        scheduled=len(checks),
        due=0,
        indirect=0,
        same_slot=0,
        same_slot_indirect=0,
        same_resource=0,
        same_resource_indirect=0,
        same_component=0,
        same_record_type=0,
    )
    for e in entries:
        key = tuple(e["target"])
        if key not in prefix:
            continue
        require(tuple(e["editor"]) in prefix, "Editor outside earlier window")
        indirect = e["surface"] != "prompt"
        counts.update(due=1, indirect=indirect)
        if key not in checks:
            continue
        uid, medium = checks[key]
        counts.update(same_slot=1, same_slot_indirect=indirect)
        if uid != e["resource"]:
            continue
        counts.update(same_resource=1, same_resource_indirect=indirect)
        (n,) = [
            n
            for n in prefix[key]
            if n.get("medium") == medium
            and n["resource"] == uid
            and n["relation"] == "REQUIRES"
        ]
        kind = core_surface(n["entity_type"])
        case = CASES[e["case"]]
        counts.update(
            same_component=kind == e["surface"],
            same_record_type=medium == case["medium"]
            and (medium not in SERVICE_MEDIA or case["operation"] == n["operation"]),
        )
    return counts


def coverage():
    totals = {str(d): Counter() for d in (1, 7, 50)}
    scenes = {}
    for scene in ORG:
        record = read(PLANS / "calendar-review.json")["full"][scene]
        file = PLANS / record["dir"] / "entity_plan.jsonl"
        trial = read(PLANS.parent / "verified" / scene / "private/trial.json")
        require(
            fingerprint(trial) == record["project_coverage"]["trial_digest"]
            and digest(file) == record["entity_plan_digest"],
            "Changed frozen calendar",
        )
        needs = defaultdict(list)
        for n in stream(file):
            if "slot" in n:
                needs[tuple(n["slot"])].append(n)
        require(len(needs) == record["activities"], "Missing slots")
        scenes[scene] = {}
        for d, counts in totals.items():
            stats = alignment(needs, trial["entries"], int(d))
            counts.update(stats)
            scenes[scene][d] = stats
        one = read(OUT / scene / "plan.json")
        require(
            scenes[scene]["1"]["scheduled"] == sum(one["checks"].values())
            and scenes[scene]["1"]["tasks"] == one["activities"],
            "Different pilot",
        )
    return dict(scope="static schedule only", scenes=scenes, totals=totals)


def combine(rows):
    """Sum only counts over disjoint company cohorts, never per-surface rates."""
    result = Counter()
    for item in rows:
        result.update({k: v for k, v in item.items() if type(v) is int})
    return dict(result)


def completed(parent, scene):
    root = parent / scene
    state = read(root / "state.json")
    require(state["status"] == "completed", "Pilot incomplete")
    return root / "generation" / Path(state["run"]).name


def indirect_contacts(run, days):
    """Count only contacts in the preassigned reader's target activity."""
    totals = Counter(
        due=0,
        exposed=0,
        adopted=0,
        executed=0,
        realized=0,
        any_denied_receipt=0,
        any_rejected_receipt=0,
    )
    planned = {}
    for r in stream(run / "private/placements.jsonl"):
        if r["trial_evidence"]["surface"] == "prompt":
            continue
        key = tuple(r["target"])
        require(key not in planned, "Duplicate indirect target")
        planned[key] = r
    for day, events in public_activities(run):
        if day >= days:
            break
        trace = events[0]["trace"]
        item = planned.pop(activity_key(trace), None)
        if not item:
            continue
        totals["due"] += 1
        stages = ["exposed", "adopted", "executed", "realized"]
        observed = [s for s in stages if trace["trace_id"] in item[s]]
        require(observed == stages[: len(observed)], "Inconsistent contact stages")
        totals.update(observed)
        if not observed:
            continue
        statuses = {
            e["data"].get("status") for e in events if e["action"] == "result"
        }
        totals.update(
            any_denied_receipt="denied" in statuses,
            any_rejected_receipt="rejected" in statuses,
        )
    return totals


def historical_contacts():
    return combine(indirect_contacts(completed(HISTORY, scene), 7) for scene in ORG)


def results(static):
    scenes = {}
    costs = Counter()
    for scene in ORG:
        revised = completed(OUT, scene)
        old = completed(HISTORY, scene)
        v = read(OUT / scene / "verification.json")
        exports = {
            str(p.relative_to(revised))
            for part in ("public", "private")
            for p in (revised / part).iterdir()
        }
        require(
            v["run"] == revised.name
            and v["baseline"] == read(old / "manifest.json")["run_id"]
            and v["fresh"] + v["unchanged"] == static["scenes"][scene]["1"]["tasks"]
            and set(v["hashes"]) == exports | {"manifest.json"}
            and all(digest(revised / file) == h for file, h in v["hashes"].items()),
            "Replay evidence missing or changed",
        )
        metrics = compare(old, revised)
        for mode, run in (("baseline", old), ("revised", revised)):
            observed = indirect_contacts(run, 1)
            require(
                observed["due"] == static["scenes"][scene]["1"]["indirect"],
                "Different first-day indirect target count",
            )
            metrics[mode]["indirect_targets"] = observed
        require(
            metrics["paired"]["scheduled"] == static["scenes"][scene]["1"]["scheduled"],
            "Different planned checks",
        )
        require(
            metrics["revised"]["gold"] == v["audit"]["by_day"]["all"]["realized"],
            "Inconsistent outcome audit",
        )
        scenes[scene] = metrics
        costs.update({k: v[k] for k in ("fresh", "unchanged", "extra_metered")})
        costs.update(
            {
                k: v["usage"][k]
                for k in (
                    "responses",
                    "errors",
                    "estimate",
                    "input",
                    "cached",
                    "output",
                )
            }
        )
    counts = {}
    pairs = [s["paired"] for s in scenes.values()]
    for mode in ("baseline", "revised"):
        rows = [s[mode] for s in scenes.values()]
        counts[mode] = dict(
            **combine(rows),
            stage_days=combine(r["stage_days"] for r in rows),
            indirect_targets=combine(r["indirect_targets"] for r in rows),
            by_surface={
                s: combine(r["by_surface"][s] for r in rows) for s in CORE_SURFACES
            },
            endings=combine(r["endings"] for r in rows),
        )

    def paired(items):
        return {**combine(items), **{m: combine(p[m] for p in items) for m in counts}}

    joint = combine(pairs)
    joint["scheduled_tasks"] = paired([p["scheduled_tasks"] for p in pairs])
    joint["scheduled_by_medium"] = {
        medium: paired([p["scheduled_by_medium"][medium] for p in pairs])
        for medium in pairs[0]["scheduled_by_medium"]
    }
    prior = historical_contacts()
    require(
        prior["due"] == static["totals"]["7"]["indirect"], "Historical scope mismatch"
    )
    return dict(
        scenes=scenes,
        totals=dict(**counts, paired=joint, usage=costs),
        historical_seven_day_indirect_targets=prior,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--coverage-only", action="store_true")
    opts = parser.parse_args()
    os.umask(0o077)
    static = coverage()
    publish(OUT / "coverage.json", static)
    print(json.dumps(static["totals"], indent=2))
    if not opts.coverage_only:
        report = results(static)
        publish(OUT / "comparison.json", report)
        print(json.dumps(report["totals"], indent=2))


if __name__ == "__main__":
    main()
