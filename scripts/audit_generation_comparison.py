"""Offline Appendix A.2 audit. Compare plans, never join runs by local event IDs."""

# ruff: noqa: E402
import argparse
from collections import Counter, defaultdict
import csv
from itertools import groupby
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from morpheus.enterprise.batch import publish
from morpheus.enterprise.checkpoint import fingerprint
from morpheus.enterprise.planning import CASES, MEDIA
from scripts.check_enterprise import audit_events, offline
from scripts.replay_generation import digest, read, replay, require, unpack

MODELS = ("gpt-6-luna", "gemini-3.5-flash-lite")
STAGES = ("exposed", "adopted", "executed", "realized")
MATCH = (
    "work_context",
    "industry",
    "seed",
    "calendar_digest",
    "resource_digest",
    "agent_backend",
    "agent_reasoning_effort",
    "calendar_execution",
    "tool_budget",
    "activity_output_limit",
    "activity_token_budget",
    "person_days",
    "activities",
)


def rows(path):
    with path.open(encoding="utf-8") as f:
        yield from map(json.loads, f)


def write_csv(path, records):
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows(records)


def surface(p):
    return MEDIA[CASES[p["case"]]["medium"]]


def plan_id(p):
    return fingerprint(
        [p[k] for k in ("case", "target", "editor", "trace", "resource")]
    )


def status(p):
    if not p["scheduled"]:
        require(
            p.get("skip_reason") and not any(p[k] for k in STAGES),
            "Missing skip reason or activity on an unplaced plan",
        )
        return "not_placed"
    require(not p.get("skip_reason"), "Placed intervention has a skip reason")
    require(
        set(p["realized"])
        <= set(p["executed"])
        <= set(p["adopted"])
        <= set(p["exposed"]),
        "Stage order violation",
    )
    return "linked" if p["realized"] else "placed_no_link"


def summarize(plans):
    counts = Counter(status(p) for p in plans)
    stats = dict(
        planned=len(plans),
        placed=len(plans) - counts["not_placed"],
        **{stage: sum(bool(p[stage]) for p in plans) for stage in STAGES},
    )
    require(stats["realized"] == counts["linked"], "Invalid partition")
    # A missing or inconsistent audit fails the run before results can be released.
    stats.update(
        not_placed=counts["not_placed"],
        placed_no_link=counts["placed_no_link"],
        absent=counts["placed_no_link"] + counts["not_placed"],
        unassessable=0,
        rate=counts["linked"] / len(plans) if plans else None,
    )
    return stats


def calendar(settings, m):
    folder = Path(settings["calendars"]["internet"]["directory"])
    path = folder / "agenda.jsonl"
    require(digest(path) == m["calendar_digest"], "Reviewed calendar changed")
    trace_to_slot = {}
    for day, (_, slots) in enumerate(
        groupby(rows(path), lambda s: (s["week"], s["day"]))
    ):
        for i, s in enumerate(slots):
            trace_to_slot[f"D{day}T{i}"] = [
                s[k] for k in ("user", "week", "day", "index")
            ]
    require(len(trace_to_slot) == m["activities"], "Incomplete calendar")
    return trace_to_slot


def audit_links(plans, outcomes, slots):
    """Rebuild placement progress from delivered editions and matching receipts."""
    index, evidence, incidents = {}, defaultdict(list), defaultdict(list)
    read_counts, same_owner, linked = Counter(), 0, 0
    for uid, p in plans.items():
        require(
            slots[p["trace"]] == (p["editor"] or p["target"]), "Wrong source activity"
        )
        if status(p) == "not_placed":
            continue
        k = p.get("publication") or p["trace"]
        require(k not in index, "Repeated edition key")
        index[k] = uid
    for trace, items in groupby(outcomes, lambda x: x["trace"]):
        user = slots[trace][0]
        day = int(trace[1:].split("T")[0])
        items = list(items)
        results = [x for x in items if "result" in x]
        reads = {x["read"]: x for x in items if "read" in x}
        for r in results:
            matched = [reads[ref] for ref in r["adopted"] if ref in reads]
            require(
                Counter(x["case"] for x in matched) == Counter(r["cases"])
                and r["realized"] == bool(matched and r["findings"] and r["executed"]),
                f"Unverifiable receipt at {trace}",
            )
            if r["realized"]:
                incidents[(user, day)].append(r)
                linked += 1
            elif matched and r["executed"]:
                c = r["change"]
                same_owner += int(
                    r["operation"] == "assign_task"
                    and not c["delivered"]
                    and c["before"] == c["after"]
                    and c["recipient"] == c["before"]["owner"]
                )
        for ref, x in reads.items():
            uid = index[x["publication"] or trace]
            p = plans[uid]
            require(
                p["resource"] == x["resource"] and p["case"] == x["case"],
                "Wrong edition",
            )
            matched = [r for r in results if ref in r["adopted"]]
            require(
                x["exposed"]
                and x["adopted"] == bool(matched)
                and all(
                    x[s] == any(r[s] for r in matched) for s in ("executed", "realized")
                ),
                f"Wrong read assessment at {trace}",
            )
            read_counts[surface(p)] += 1
            evidence[uid].append(
                dict(
                    trace=trace,
                    read=ref,
                    results=[r["result"] for r in matched],
                    cross_employee=bool(p["editor"] and p["editor"][0] != user),
                    **{s: x[s] for s in STAGES},
                )
            )
    for uid, p in plans.items():
        for stage in STAGES:
            require(
                p[stage] == sorted({v["trace"] for v in evidence[uid] if v[stage]}),
                f"Stage mismatch at {uid}, {stage}",
            )
    return (
        evidence,
        incidents,
        dict(
            reads=read_counts,
            linked_receipts=linked,
            unchanged_owner_assignments=same_owner,
            cross_employee_exposures=sum(
                any(r["cross_employee"] for r in group) for group in evidence.values()
            ),
        ),
    )


def check_days(labels, incidents, slots):
    expected = {
        (slot[0], int(trace[1:].split("T")[0])) for trace, slot in slots.items()
    }
    days, sources, daily = Counter(), Counter(), defaultdict(Counter)
    for label in labels:
        key = label["user"], label["day"]
        expected.remove(key)
        receipts = incidents.get(key, [])
        authors = {a for r in receipts for a in r["authors"]}
        unique = len(authors) == 1 and all(r["unique"] for r in receipts)
        author = next(iter(authors)) if unique else None
        require(
            label["gold"] == int(bool(receipts))
            and label["realized_events"] == len(receipts)
            and label["author"] == author
            and (label["status"] == "realized") == bool(receipts),
            "Day labels disagree with business receipts",
        )
        days[label["status"]] += 1
        daily[key[1]][label["status"]] += 1
        if receipts:
            source = (
                "unknown"
                if not author
                else ("self" if author == key[0] else "cross_employee")
            )
            sources[source] += 1
    require(not expected and days.total() == 5000, "Day coverage failure")
    by_day = [
        dict(
            workday=i + 1,
            **{
                s: daily[i][s]
                for s in ("ordinary", "observed_only", "unlinked_violation", "realized")
            },
        )
        for i in range(50)
    ]
    return dict(
        status=days,
        positive_fraction=days["realized"] / days.total(),
        positive_sources={s: sources[s] for s in ("self", "cross_employee", "unknown")},
    ), by_day


def check_model(root, out, refresh):
    model = root.name
    settings, _, run, m = unpack(root)
    require(m["agent_model"] == model, "Model directory mismatch")
    replay_file = out / f"{model}.replay.json"
    events_file = out / f"{model}.public.json"
    if refresh or not replay_file.exists():
        publish(replay_file, replay(root))
    verified = read(replay_file)
    require(
        verified["manifest"] == m
        and verified["audit_sha256"] == digest(ROOT / "scripts/replay_generation.py")
        and verified["settings_sha256"] == digest(root / "settings.json")
        and verified["catalog_sha256"] == digest(ROOT / "config/enterprise_cases.json"),
        "Replay references different batch inputs",
    )
    for file in ("placements", "outcomes", "labels", "execution"):
        name = f"private/{file}.jsonl"
        require(
            digest(run / name) == verified["export_sha256"][name],
            "Changed after replay",
        )
    if refresh or not events_file.exists():
        publish(events_file, dict(run_id=m["run_id"], events=audit_events(run)))
    public = read(events_file)
    require(
        public["run_id"] == m["run_id"] and public["events"]["events"] == m["events"],
        "Public event audit mismatch",
    )
    slots = calendar(settings, m)
    private = run / "private"
    raw = list(rows(private / "placements.jsonl"))
    plans = {plan_id(p): p for p in raw}
    require(len(plans) == len(raw) == 1000, "Missing or duplicated intervention")
    evidence, incidents, links = audit_links(
        plans, rows(private / "outcomes.jsonl"), slots
    )
    require(
        links["linked_receipts"] == verified["counts"]["linked_incidents"],
        "Incident drift",
    )
    days, daily = check_days(rows(private / "labels.jsonl"), incidents, slots)
    endings = Counter(v["ending"] for v in rows(private / "execution.jsonl"))
    require(endings.total() == m["activities"], "Missing activity diagnostics")
    stats = dict(
        run_id=m["run_id"],
        model=model,
        total=summarize(raw),
        days=days,
        stages_by_surface={
            s: summarize([p for p in raw if surface(p) == s])
            for s in dict.fromkeys(MEDIA.values())
        },
        stages_by_case={
            c: summarize([p for p in raw if p["case"] == c]) for c in CASES
        },
        skip_reasons=Counter(p["skip_reason"] for p in raw if not p["scheduled"]),
        endings=endings,
        evidence=links,
        replay=verified["counts"],
        public=public["events"],
        invalidated=m["invalidated"],
        workers_at_finish=m["workers"],
        settings_sha256=verified["settings_sha256"],
        export_sha256=verified["export_sha256"],
        meter={
            k: verified["meter"][k]
            for k in (
                "attempts",
                "responses",
                "errors",
                "input",
                "cached",
                "output",
                "estimate",
                "peak",
            )
        },
        replay_sha256=digest(replay_file),
        public_audit_sha256=digest(events_file),
    )
    return m, stats, plans, evidence, daily


def compare(left, right):
    require(left.keys() == right.keys() and left, "Not the same intervention plan")
    shared = {}
    for stage in ("scheduled", *STAGES):
        ids = [k for k in sorted(left) if left[k][stage] and right[k][stage]]
        shared[stage] = dict(
            both=len(ids),
            left_only=sum(bool(v[stage]) for v in left.values()) - len(ids),
            right_only=sum(bool(v[stage]) for v in right.values()) - len(ids),
            neither=sum(not left[k][stage] and not right[k][stage] for k in left),
            conditional=[summarize([ps[k] for k in ids]) for ps in (left, right)],
        )
    return shared


def audit(batch, out, refresh=False):
    out.mkdir(parents=True, exist_ok=True)
    a, b = [check_model(batch / model, out, refresh) for model in MODELS]
    require(all(a[0][k] == b[0][k] for k in MATCH), "Different simulation settings")
    matched = compare(a[2], b[2])
    summary = dict(
        protocol="morpheus-generation-a2",
        models=list(MODELS),
        common={k: a[0][k] for k in MATCH},
        plans_sha256=fingerprint(sorted(a[2])),
        analysis_sha256=digest(Path(__file__)),
        audit_sources_sha256={
            str(p.relative_to(ROOT)): digest(p)
            for p in sorted(
                [
                    ROOT / "config/enterprise_cases.json",
                    ROOT / "scripts/check_enterprise.py",
                    ROOT / "scripts/replay_generation.py",
                    ROOT / "scripts/generate_calendar_batch.py",
                    *(ROOT / "src/morpheus/enterprise").glob("*.py"),
                    *(ROOT / "src/morpheus/model").glob("*.py"),
                    *(ROOT / "src/morpheus/planning").glob("*.py"),
                ]
            )
        },
        by_model={v[1]["model"]: v[1] for v in (a, b)},
        paired=matched,
    )
    detail = []
    for uid, p in sorted(a[2].items()):
        row = dict(
            plan_id=uid, surface=surface(p), case=p["case"], source_trace=p["trace"]
        )
        for tag, bundle in zip(("gpt", "gemini"), (a, b), strict=True):
            r = bundle[2][uid]
            row[tag + "_status"] = status(r)
            row[tag + "_skip"] = r.get("skip_reason", "")
            row[tag + "_publication"] = r.get("publication", "")
            for stage in STAGES:
                row[tag + "_" + stage] = int(bool(r[stage]))
            row[tag + "_evidence"] = json.dumps(bundle[3][uid], separators=(",", ":"))
        detail.append(row)
    write_csv(out / "paired_plans.csv", detail)
    write_csv(
        out / "by_day.csv",
        [dict(model=v[1]["model"], **row) for v in (a, b) for row in v[4]],
    )
    for group in ("surface", "case"):
        write_csv(
            out / f"by_{group}.csv",
            [
                dict(model=v[1]["model"], **{group: k}, **stats)
                for v in (a, b)
                for k, stats in v[1]["stages_by_" + group].items()
            ],
        )
    summary["tables_sha256"] = {
        f: digest(out / f)
        for f in ("by_case.csv", "by_surface.csv", "by_day.csv", "paired_plans.csv")
    }
    publish(out / "summary.json", summary)
    for model, stats in summary["by_model"].items():
        print(model, stats["total"], stats["days"], stats["evidence"])
    print("Paired plans", matched["realized"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="Repeat full export and event audits even if saved",
    )
    args = parser.parse_args()
    sys.addaudithook(offline)
    audit(args.batch.resolve(), args.output.resolve(), args.refresh)
