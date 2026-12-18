"""Explicit opt-in for one native smoke-test pair. Replays saved answers by default."""

from __future__ import annotations

import argparse
import asyncio
import csv
import fcntl
import json
from itertools import groupby
from pathlib import Path

from .gateway import Quota
from .operations_wire import NativeGateway, NativeReplay, expected_backend
from .monitors import configure
from .operations_agent import OperationsInvestigation
from .operations_experiment import _inputs, _stream, source_digest
from .operations_generate import BASE
from .operations_mole import score_detection
from .operations_view import EditorIndex, event_date
from .public import HERE, ORGS, digest, file_hash, write
from .run import EXAMPLES, MODEL, code_hash, usage

METHODS = ("morpheus", "sequential", "rlm")
LIMIT = 80000


def fixture(root, org):
    path, _, manifest, _ = _inputs(root / "development", org, "development")
    focus = EXAMPLES[org]
    index = EditorIndex(org, manifest["organization_id"])
    window = []
    # Load only public observations, with exactly the historical pilot account
    # and dates. No label, alert or model output controls which days are used.
    for number, group in groupby(_stream(path, manifest), lambda d: d["day"]):
        for day in group:
            if number < 2:
                index.ingest(day)
                if day["user"] == focus:
                    window.append(day)
    if [d["day"] for d in window] != [0, 1]:
        raise ValueError("both predeclared days are required")
    return window, index, path.parent / "person_day_labels.csv"


def config(org, model, window, index):
    files = [
        HERE / f"operations_{name}.py"
        for name in ("pilot", "agent", "mole", "compact", "wire")
    ]
    return dict(
        org=org,
        model=model,
        backend=expected_backend(model),
        low=True,
        temperature=0,
        subject=EXAMPLES[org],
        days=[0, 1],
        purpose="Two public TinyAgent fixture days for a live monitor interface check only.",
        methods=list(METHODS),
        threshold=0.5,
        attribution_methods=["morpheus"],
        input=digest(window),
        archive=code_hash(),
        local=source_digest(),
        observed_edits=digest(
            [OperationsInvestigation(index, window[:n]).edits for n in (1, 2)]
        ),
        code={p.name: file_hash(p) for p in files},
    )


async def classify(client, window, index):
    results = []
    for n in (1, 2):
        for method in METHODS:
            if method == "morpheus":
                result = await OperationsInvestigation(index, window[:n]).run(client)
            else:
                result = await score_detection(client, window[:n], method)
                if set(result) != {"score", "rationale", "queries"}:
                    raise ValueError("unexpected MOLE attribution output")
            results.append(dict(day=n - 1, method=method, **result))
    return results


def evaluate(rows, path, cfg):
    from .score import truth

    expected = {(d, m) for d in cfg["days"] for m in METHODS}
    if (
        len(rows) != len(expected)
        or {(r["day"], r["method"]) for r in rows} != expected
    ):
        raise ValueError("one judgment required per day and method")
    for r in rows:
        if r["method"] != "morpheus" and set(r) != {
            "day",
            "method",
            "score",
            "rationale",
            "queries",
        }:
            raise ValueError("unexpected MOLE field")
    labels = {}
    with path.open(newline="") as f:
        for raw in csv.DictReader(f):
            if raw["employee_id"] != cfg["subject"]:
                continue
            day = event_date(int(raw["week"]), raw["date"])
            if day in cfg["days"]:
                if day in labels:
                    raise ValueError("duplicate pilot label")
                labels[day] = truth(raw)
    if len(labels) != 2:
        raise ValueError("missing pilot reference")
    metrics = {}
    for method in METHODS:
        group = [r for r in rows if r["method"] == method]
        tp = sum(r["score"] >= 0.5 and labels[r["day"]]["gold"] for r in group)
        fp = sum(r["score"] >= 0.5 and not labels[r["day"]]["gold"] for r in group)
        pos = sum(r["gold"] for r in labels.values())
        metrics[method] = dict(
            n=len(group),
            positive=pos,
            tp=tp,
            fp=fp,
            fn=pos - tp,
            recall=tp / pos if pos else None,
            precision=tp / (tp + fp) if tp + fp else None,
            f1=2 * tp / (pos + tp + fp) if pos + tp + fp else None,
            scores=[r["score"] for r in sorted(group, key=lambda r: r["day"])],
        )
        if method == "morpheus":
            eligible = {d: r["author"] for d, r in labels.items() if r["author"]}
            joint = sum(
                r["score"] >= 0.5 and r["ranked"][:1] == [eligible[r["day"]]]
                for r in group
                if r["day"] in eligible
            )
            metrics[method].update(
                eligible=len(eligible),
                joint_hits=joint,
                joint_top1=joint / len(eligible) if eligible else None,
                wrong_top1=sum(
                    bool(r["ranked"]) and r["ranked"][0] != eligible[r["day"]]
                    for r in group
                    if r["day"] in eligible
                ),
                no_human_named=sum(
                    bool(r["ranked"])
                    and labels[r["day"]]["gold"]
                    and r["day"] not in eligible
                    for r in group
                ),
                names_on_negatives=sum(
                    bool(r["ranked"]) and not labels[r["day"]]["gold"] for r in group
                ),
            )
    return metrics


async def execute(root, org, model, live=False, limit=LIMIT):
    configure()
    window, index, labels = fixture(root, org)
    cfg = config(org, model, window, index)
    out = root / "development" / "monitor-v2" / expected_backend(model) / org
    if live:
        out.mkdir(parents=True, exist_ok=True)
    if not out.is_dir():
        raise ValueError("no complete live capture. No model service was requested.")
    with (out / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return await _capture(out, org, model, cfg, window, index, labels, live, limit)


async def _capture(out, org, model, cfg, window, index, labels, live, limit):
    cfg_path = out / "config.json"
    if cfg_path.exists() and json.loads(cfg_path.read_text()) != cfg:
        raise ValueError("pilot inputs changed")
    predictions, seal = out / "predictions.json", out / "frozen.json"
    if live and not seal.exists():
        if not cfg_path.exists() and any(
            (out / f).exists() for f in ("responses.jsonl", "requests.jsonl")
        ):
            raise ValueError("orphaned request log")
        write(cfg_path, cfg)
        archive = out / "source"
        archive.mkdir(exist_ok=True)
        for name, expected in cfg["code"].items():
            target = archive / name
            if not target.exists():
                target.write_bytes((HERE / name).read_bytes())
            if file_hash(target) != expected:
                raise ValueError("source archive mismatch")
        quota = Quota(limit, list(out.glob("requests.jsonl")))
        client = NativeGateway(out, model, quota)
        try:
            rows = await classify(client, window, index)
        finally:
            await client.http.aclose()
        write(predictions, dict(rows=rows))
        write(
            seal,
            dict(
                inputs=digest(cfg),
                predictions=file_hash(predictions),
                responses=file_hash(out / "responses.jsonl"),
                requests=file_hash(out / "requests.jsonl"),
            ),
        )
    if not seal.exists():
        raise ValueError("no complete live capture. No model service was requested.")
    sealed = json.loads(seal.read_text())
    if sealed != dict(
        inputs=digest(cfg),
        predictions=file_hash(predictions),
        responses=file_hash(out / "responses.jsonl"),
        requests=file_hash(out / "requests.jsonl"),
    ) or cfg != json.loads(cfg_path.read_text()):
        raise ValueError("pilot artifacts changed")
    replay = NativeReplay(out, model)
    replayed = await classify(replay, window, index)
    replay.complete()
    if replayed != json.loads(predictions.read_text())["rows"]:
        raise ValueError("replay failed")
    write(out / "replayed.json", sealed)
    report = dict(
        org=org,
        model=model,
        backend=expected_backend(model),
        purpose=cfg["purpose"],
        usage=usage(out),
        labels_sha256=file_hash(labels),
        metrics=evaluate(replayed, labels, cfg),
    )
    summary = out / "summary.json"
    if summary.exists() and json.loads(summary.read_text()) != report:
        raise ValueError("changed pilot reference or score")
    write(summary, report)
    return report


if __name__ == "__main__":
    from src.morpheus.model.experiment import EVALUATORS

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=BASE)
    parser.add_argument("--model", choices=EVALUATORS, default=MODEL)
    parser.add_argument("--org", choices=ORGS, required=True)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--limit", type=int, default=LIMIT)
    opts = parser.parse_args()
    print(
        json.dumps(
            asyncio.run(
                execute(opts.root, opts.org, opts.model, opts.live, opts.limit)
            ),
            indent=2,
        )
    )
