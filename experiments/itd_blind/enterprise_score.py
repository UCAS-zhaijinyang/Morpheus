"""Private offline scoring only after a complete independent prediction replay."""

import argparse
from collections import Counter
import asyncio
import json
from pathlib import Path

from .enterprise_campaign import campaign, read
from .operations_evaluate import summarize
from .public import METHODS, compact, file_hash, write


def score(run, out):
    cfg = read(out / "config.json")
    seal = asyncio.run(campaign(run, out, "replay", cfg["model"]))
    label_file = run / "private/labels.jsonl"
    key = file_hash(label_file)
    refs = {}
    with label_file.open() as f:
        for row in map(json.loads, f):
            pair = (row["user"], row["day"])
            if row["run"] != cfg["run"] or pair in refs or row["gold"] not in (0, 1):
                raise ValueError("foreign or ambiguous reference")
            refs[pair] = row
    rows = {method: [] for method in METHODS}
    with (out / "predictions.jsonl").open() as f:
        for pred in map(json.loads, f):
            method = pred["method"]
            ref = refs[pred["user"], pred["day"]]
            row = dict(
                org=cfg["industry"],
                user=ref["user"],
                day=ref["day"],
                score=pred["score"],
                pred=int(pred["score"] >= cfg["threshold"]),
                gold=ref["gold"],
            )
            if method == "morpheus":
                row.update(author=ref["author"], ranked=pred["ranked"])
            rows[method].append(row)
    if (
        len(refs) != cfg["days"]
        or file_hash(label_file) != key
        or file_hash(out / "predictions.jsonl") != seal["predictions"]
    ):
        raise ValueError("inputs changed or label count mismatch")
    if {r["gold"] for r in refs.values()} != {0, 1}:
        raise ValueError("binary benchmark requires both classes")
    report = dict(
        run=cfg["run"],
        labels=key,
        reference_status=Counter(r["status"] for r in refs.values()),
        frozen=seal,
        metrics={m: summarize(m, batch) for m, batch in rows.items()},
    )
    write(out / "metrics.json", report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    print(compact(score(args.run, args.out)))
