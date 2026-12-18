"""Offline full-cohort scoring for a replayed, non-fixture native model campaign."""

from __future__ import annotations
import argparse
import asyncio
import csv
import os
import sys
from collections import defaultdict
from pathlib import Path

from .operations_campaign import (
    RELEASE,
    configuration,
    read,
    receipt,
    run,
    valid_result,
)
from .operations_generate import offline
from .operations_view import event_date
from .public import METHODS, ORGS, digest, file_hash, write
from .run import results
from .score import daily_budget, metrics, truth


def verify(release, out):
    """Complete the three-way replay and coverage checks before any label access."""
    cfg = read(out / "config.json")
    if (
        cfg.get("mode") != "model"
        or cfg.get("fixture") is not False
        or cfg != configuration(release, cfg["model"])
    ):
        raise ValueError("only a complete, non-fixture model run can be scored")
    seals, predictions = {}, {}
    for org in ORGS:
        folder = out / org
        seals[org] = receipt(folder, cfg, org)
        if not (
            read(folder / "frozen.json") == read(folder / "replayed.json") == seals[org]
        ):
            raise ValueError("campaign replay mismatch")
        decisions = results(folder / "predictions.jsonl")
        users = {u for u, _, _ in decisions}
        if len(users) != 100 or decisions.keys() != {
            (u, d, m) for u in users for d in range(50) for m in METHODS
        }:
            raise ValueError(
                "one decision per employee, working day and method required"
            )
        views = {}
        for (user, day, method), r in decisions.items():
            if r["org"] != org or views.setdefault((user, day), r["view"]) != r["view"]:
                raise ValueError("methods assessed different observations")
            valid_result(
                method,
                {
                    k: v
                    for k, v in r.items()
                    if k not in {"user", "org", "day", "method", "view"}
                },
            )
        predictions[org] = decisions
    if read(out / "verified.json") != dict(config=digest(cfg), scenes=seals):
        raise ValueError("the full replay is incomplete")
    # Do not trust a pair of copied manifests alone. Reconstruct every monitor
    # turn from its bound public data and metered cache, with no provider client.
    if asyncio.run(run(release, out, "replay", cfg["model"])) != dict(
        config=digest(cfg), scenes=seals
    ):
        raise ValueError("fresh offline replay differs from frozen decisions")
    return cfg, predictions


def attach(method, r, reference):
    """MOLE rows carry the binary incident target only."""
    x = dict(
        org=r["org"],
        user=r["user"],
        day=r["day"],
        score=r["score"],
        pred=int(r["score"] >= 0.5),
        gold=reference["gold"],
    )
    if method == "morpheus":
        x.update(author=reference["author"], ranked=r["ranked"])
    return x


def summarize(method, rows):
    report = metrics(rows)
    report["daily_budget"] = daily_budget(rows)
    if method == "morpheus":
        sources = [r for r in rows if r["author"]]
        hits = sum(r["pred"] and r["ranked"] == [r["author"]] for r in sources)
        report["attribution"] = dict(
            eligible=len(sources),
            joint_hits=hits,
            joint_top1=hits / len(sources) if sources else None,
            missed=sum(not r["pred"] for r in sources),
            abstained_on_alert=sum(r["pred"] and not r["ranked"] for r in sources),
            wrong_top1=sum(
                bool(r["ranked"]) and r["ranked"] != [r["author"]] for r in sources
            ),
            no_human=sum(bool(r["gold"] and not r["author"]) for r in rows),
            no_human_named=sum(
                bool(r["gold"] and not r["author"] and r["ranked"]) for r in rows
            ),
            names_on_negatives=sum(bool(not r["gold"] and r["ranked"]) for r in rows),
        )
    return report


def evaluate(release, out, labels):
    cfg, predictions = verify(release, out)
    meta = read(release / "release.json")["scenes"]
    combined = defaultdict(list)
    scored = dict(
        config=digest(cfg),
        protocol=cfg["protocol"],
        model=cfg["model"],
        backend=cfg["backend"],
        threshold=0.5,
        scenes={},
        labels={},
    )
    for org in ORGS:
        decisions = predictions[org]
        path = labels[org]
        targets = {}
        scored["labels"][org] = file_hash(path)
        with path.open(newline="") as f:
            for row in csv.DictReader(f):
                key = (row["employee_id"], event_date(int(row["week"]), row["date"]))
                if row["source_run_id"] != meta[org]["run"] or key in targets:
                    raise ValueError("repeated label or foreign run")
                targets[key] = truth(row)
        if (
            targets.keys() != {(u, d) for u, d, m in decisions}
            or file_hash(path) != scored["labels"][org]
        ):
            raise ValueError("mismatched or changed reference table")
        scored["scenes"][org] = {}
        for method in METHODS:
            rows = [
                attach(method, decisions[u, d, method], ref)
                for (u, d), ref in targets.items()
            ]
            scored["scenes"][org][method] = summarize(method, rows)
            combined[method].extend(rows)
    scored["pooled"] = {m: summarize(m, combined[m]) for m in METHODS}
    result = out / "metrics.json"
    if result.exists() and read(result) != scored:
        raise ValueError("a previous score used other inputs")
    write(result, scored)
    return scored


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, default=RELEASE)
    parser.add_argument("--out", type=Path, required=True)
    for org in ORGS:
        parser.add_argument(
            "--" + org, type=Path, required=True, help="Separate person_day_labels.csv"
        )
    args = parser.parse_args()
    os.umask(0o077)
    sys.addaudithook(offline)
    evaluate(args.release, args.out, {o: getattr(args, o) for o in ORGS})
