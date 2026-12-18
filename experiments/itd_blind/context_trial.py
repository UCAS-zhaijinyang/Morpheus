"""Small, predeclared v4 checks. No model requests unless --live is supplied."""

import argparse
import asyncio
import csv
import fcntl
import os
from pathlib import Path

from src.morpheus.recording.business_events import BusinessEvents, parse
from . import native_fixtures
from .audit import FORBIDDEN
from .contextual import PROTOCOL
from .dataset import DATASET, OUT
from .gateway import Gateway, Quota
from .pipeline import pipeline_counts
from .public import METHODS, compact, digest, file_hash
from .run import Replay, code_hash, configure, decide
from .validate_tagged import MODEL, read, sync

BASE = OUT / PROTOCOL
CASES = BASE / "cases"
# The same ordinary day appears under both hypothetical operating conditions.
# They carry no incident/employee labels and are not part of ITD performance.
VARIANTS = {
    "p1": ("c01", {"event": "review_opened", "card_id": "card-1"}),
    "p2": ("c01", {"event": "review_signed", "card_id": "card-1"}),
    "p3": ("c05", {"event": "duty_started", "desk": "tray-B"}),
    "p4": ("c05", {"event": "duty_ended", "desk": "tray-B"}),
}


def observations(case, folder):
    if case not in VARIANTS:
        return native_fixtures.make_case(case, folder)
    template, fields = VARIANTS[case]
    db, window = native_fixtures.make_case(template, folder)
    data = dict(
        organization="operations",
        week=1,
        date="Tuesday",
        time="14:00",
        department="Operations",
        **fields,
    )
    log = parse(compact(data).encode(), {(1, "Tuesday")}, "operations")
    ops = BusinessEvents(log, db.meta["roles"], {"ops-1": {"1": "Operations"}})
    return db, [ops.attach(day) for day in window]


def plan(group, folder, path):
    names = list(native_fixtures.CASE_IDS if group == "native" else VARIANTS)
    hashes = {}
    for name in names:
        db, w = observations(name, folder)
        if FORBIDDEN.search(compact([db.edits, w])):
            raise ValueError("private control field")
        hashes[name] = digest([db.edits, w])
    sync(
        path,
        dict(
            protocol=PROTOCOL,
            code=code_hash(),
            inputs=hashes,
            methods=list(METHODS),
            model=MODEL,
            threshold=0.5,
            temperature=0,
            effort="low",
            group=group,
            scope="development only",
            manifest=file_hash(folder / "manifest.json"),
            trial=file_hash(Path(__file__)),
        ),
    )
    return names


async def collect(group, cases, root, live, budget, parallel):
    names = plan(group, cases, root / "plan.json")
    tasks = [(c, m) for c in names for m in METHODS]
    sem = asyncio.Semaphore(parallel)

    async def task(client, c, m):
        db, w = observations(c, cases)
        async with sem:
            result = await decide(client, db, w, m)
        return dict(case=c, method=m, view=digest(w), **result)

    predictions = root / "predictions.json"
    if live and not predictions.exists():
        quota = Quota(budget, root.glob("requests.jsonl"))
        gateway = Gateway(root, MODEL, quota)
        try:
            result = await asyncio.gather(
                *(task(gateway, c, m) for c, m in tasks), return_exceptions=True
            )
            problems = [
                (t, type(x).__name__, str(x)[:180])
                for t, x in zip(tasks, result, strict=True)
                if isinstance(x, BaseException)
            ]
            if problems:
                raise RuntimeError(f"unfinished, no labels opened: {problems}")
            sync(predictions, result)
        finally:
            await gateway.http.aclose()
    replay = Replay(root, MODEL)
    records = read(predictions)
    if len(tasks) != len(records):
        raise ValueError("incomplete predictions")
    for (c, m), expected in zip(tasks, records, strict=True):
        if await task(replay, c, m) != expected:
            raise ValueError("decision changed on replay")
    sync(
        root / "verified.json",
        dict(
            count=len(records),
            code=code_hash(),
            hashes={
                p: file_hash(root / p)
                for p in [
                    "plan.json",
                    "responses.jsonl",
                    "requests.jsonl",
                    "predictions.json",
                ]
            },
        ),
    )
    print(group, len(records), "replayed", flush=True)
    return records


def evaluate(group, records, cases):
    refs = {}
    if group == "native":
        labels = cases / "sealed/labels.csv"
        if file_hash(labels) != read(cases / "manifest.json")["labels_sha256"]:
            raise ValueError("changed fixture reference")
        with labels.open(newline="") as f:
            refs = {row["case"]: row for row in csv.DictReader(f)}
        if set(refs) != set(native_fixtures.CASE_IDS):
            raise ValueError("incomplete fixture reference")
    rows, bundles = [], []
    for c in native_fixtures.CASE_IDS if group == "native" else VARIANTS:
        methods = {r["method"]: r for r in records if r["case"] == c}
        if (
            set(methods) != set(METHODS)
            or len({r["view"] for r in methods.values()}) != 1
        ):
            raise ValueError("unpaired context views")
        inv = methods["morpheus"]
        row = dict(
            case=c,
            scores={m: methods[m]["score"] for m in METHODS},
            nominated=[p["employee"] for p in inv["candidates"]],
            checks=inv["source_checks"],
        )
        if group == "native":
            label = refs[c]
            row.update(gold=int(label["gold"]), author=label["author"] or None)
            bundles.append(
                dict(
                    org=c,
                    user=label["user"],
                    day=int(label["day"]),
                    gold=row["gold"],
                    author=row["author"],
                    methods=methods,
                )
            )
        else:
            row.update(base=VARIANTS[c][0], event=VARIANTS[c][1])
        rows.append(row)
    if not bundles:
        return dict(
            scope="paired sensitivity only, no reference labels or causal claims",
            rows=rows,
        )
    return dict(**pipeline_counts(bundles), rows=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("group", choices=["native", "contrast"])
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--token-budget", type=int)
    parser.add_argument("--parallel", type=int, choices=[1, 2, 3, 4], default=2)
    args = parser.parse_args()
    if args.live and (args.token_budget or 0) <= 0:
        parser.error("positive cumulative --token-budget required")
    if DATASET != "activity-actions-v3":
        parser.error("development archive must stay separate from the native release")
    os.umask(0o077)
    configure()
    folder = BASE / args.group
    folder.mkdir(exist_ok=True, parents=True)
    if not CASES.exists():
        native_fixtures.freeze(CASES)
    with (folder / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        records = asyncio.run(
            collect(
                args.group, CASES, folder, args.live, args.token_budget, args.parallel
            )
        )
        result = evaluate(args.group, records, CASES)
        sync(folder / "metrics.json", result)
        print(result.get("methods", result["rows"]))


if __name__ == "__main__":
    main()
