"""Phase 1B on the detached replay release. Default is an offline replay and score.

Keep these six predeclared employee-days separate from both the development
fixture pilot and the 15,000-day campaign. Never open labels during capture.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import fcntl
import json
import os
from pathlib import Path
import sys

from .gateway import Quota
from .monitors import configure
from .operations_agent import OperationsInvestigation
from .operations_blind import observations
from .operations_campaign import RELEASE, configuration, read, valid_result
from .operations_generate import offline
from .operations_mole import score_detection
from .operations_pilot import evaluate
from .operations_view import event_date
from .operations_wire import NativeGateway, NativeReplay
from .public import HERE, METHODS, ORGS, OUT, clean, digest, file_hash, write
from .run import EXAMPLES, MODEL, usage

FOLDER = OUT / "pilot" / "replayed-operations-v4-phase1b"
DAYS = (0, 1)


def plan():
    cfg = configuration(RELEASE, MODEL)
    if cfg["protocol"] != "replayed-operations-v4" or set(EXAMPLES) != set(ORGS):
        raise ValueError("expected the three replayed organizations")
    return dict(campaign=cfg, purpose="Phase 1B smoke only", accounts=EXAMPLES,
                days=list(DAYS), driver=file_hash(Path(__file__)),
                evaluator=file_hash(HERE / "operations_pilot.py"))


def fixed(path, value):
    if path.exists():
        if read(path) != value:
            raise ValueError(f"changed artifact: {path.name}")
    else:
        write(path, value)


async def classify(org, client):
    rows = []
    for window, index in observations(RELEASE, org):
        day = window[-1]
        if day["day"] not in DAYS:
            break
        if day["user"] != EXAMPLES[org]:
            continue
        if clean(window) != window or [d["day"] for d in window] != list(DAYS[:day["day"] + 1]):
            raise ValueError("private field or unexpected history")
        for method in METHODS:
            if method == "morpheus":
                inv = OperationsInvestigation(index, window)
                if clean(inv.observations()) != inv.observations():
                    raise ValueError("unexpected private editor data")
                result = await inv.run(client)
            else:
                result = await score_detection(client, window, method)
            valid_result(method, result)
            rows.append(dict(day=day["day"], method=method, **result))
            if isinstance(client, NativeGateway):
                print(org, day["day"] + 1, method, "ok", client.quota.used, flush=True)
        if day["day"] == DAYS[-1]:
            break
    if [(r["day"], r["method"]) for r in rows] != [(d, m) for d in DAYS for m in METHODS]:
        raise ValueError("missing or duplicate pilot day")
    return rows


def seal(folder, cfg):
    return dict(config=digest(cfg), org=folder.name, usage=usage(folder),
                hashes={name:file_hash(folder / name) for name in
                        ("predictions.json", "requests.jsonl", "responses.jsonl")})


async def run(live, budget):
    configure()
    cfg = plan()
    if not live and not (FOLDER / "frozen.json").is_file():
        raise ValueError("missing complete Phase 1B capture")
    fixed(FOLDER / "config.json", cfg)
    quota = Quota(budget, FOLDER.glob("*/requests.jsonl")) if live else None
    seals = {}
    for org in ORGS:
        folder = FOLDER / org
        folder.mkdir(exist_ok=True)
        frozen = folder / "frozen.json"
        if not frozen.exists() and live:
            client = NativeGateway(folder, MODEL, quota)
            try:
                rows = await classify(org, client)
            finally:
                await client.http.aclose()
            fixed(folder / "predictions.json", dict(rows=rows))
            write(frozen, seal(folder, cfg))
        seals[org] = seal(folder, cfg)
        if read(frozen) != seals[org]:
            raise ValueError("capture changed")
    if plan() != cfg:
        raise ValueError("release or code changed during capture")
    fixed(FOLDER / "frozen.json", seals)
    sys.addaudithook(offline)
    for org in ORGS:
        folder = FOLDER / org
        replay = NativeReplay(folder, MODEL)
        rows = await classify(org, replay)
        replay.complete()
        if (rows != read(folder / "predictions.json")["rows"]
            or seal(folder, cfg) != seals[org]):
            raise ValueError("replay mismatch")
        fixed(folder / "replayed.json", seals[org])
    fixed(FOLDER / "replayed.json", seals)
    print("18 judgments replayed offline", flush=True)


def score():
    """Called only after an independent offline run verifies all three captures."""
    meta = read(RELEASE / "release.json")["scenes"]
    report = dict(config=digest(read(FOLDER / "config.json")), scenes={})
    for org in ORGS:
        folder = FOLDER / org
        path = RELEASE.parent / org / "person_day_dataset/person_day_labels.csv"
        labels_hash = file_hash(path)
        statuses = {}
        with path.open(newline="") as f:
            for row in csv.DictReader(f):
                if row["source_run_id"] != meta[org]["run"]:
                    raise ValueError("foreign reference")
                day = event_date(int(row["week"]), row["date"])
                if row["employee_id"] == EXAMPLES[org] and day in DAYS:
                    statuses[str(day)] = row["status"]
        rows = read(folder / "predictions.json")["rows"]
        metrics = evaluate(rows, path, dict(subject=EXAMPLES[org], days=list(DAYS)))
        if labels_hash != file_hash(path):
            raise ValueError("changed labels")
        report["scenes"][org] = dict(usage=usage(folder), labels_sha256=labels_hash,
                                    statuses=statuses, metrics=metrics)
    fixed(FOLDER / "summary.json", report)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--token-budget", type=int)
    args = parser.parse_args()
    if args.live and (not args.token_budget or args.token_budget < 1):
        parser.error("positive cumulative --token-budget required for capture")
    os.umask(0o077)
    if args.live:
        FOLDER.mkdir(parents=True, exist_ok=True)
    else:
        sys.addaudithook(offline)

    def guard(event, params):
        if event == "open" and "person_day_labels" in str(params[0]) and not scoring:
            raise RuntimeError("label access before replay")

    scoring = False
    sys.addaudithook(guard)
    with (FOLDER / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        asyncio.run(run(args.live, args.token_budget))
        if not args.live:
            scoring = True
            score()
