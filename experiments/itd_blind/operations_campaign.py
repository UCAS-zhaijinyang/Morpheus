"""Run the three native monitors on a detached release, with no access to labels.

By default use an offline transport check with fixed, non-scoreable replies.
A real run requires a non-fixture release, --mode live and a cumulative limit.
An interrupted stream resumes from exact accepted exchanges. Replay is offline.
"""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
import fcntl
import json
import os
from pathlib import Path
import sys

from .gateway import Quota
from .investigator import validate_score
from .monitors import configure
from .operations_agent import OperationsInvestigation
from .operations_blind import load, observations
from .operations_check import TransportCheck, signature
from .operations_generate import offline
from .operations_mole import score_detection
from .operations_wire import NativeGateway, NativeReplay, expected_backend
from .public import HERE, METHODS, ORGS, ROOT, WINDOW, compact, digest, file_hash, write
from .run import EVALUATORS, MODEL, results, usage

RELEASE = ROOT / "output/morpheus/native-operations-v4"
OUT = ROOT / "output/itd/blind/native-operations-v4"
_REPLAY = ROOT / "output/morpheus/activity-actions-v3"
if (_REPLAY / "operations_replay.json").is_file():
    RELEASE = _REPLAY / "public-operations"
    OUT = ROOT / "output/itd/blind/replayed-operations-v4"


def read(path):
    return json.loads(path.read_text())


def configuration(release, model, *, check=False):
    files = {"release.json", *(f"{org}.jsonl" for org in ORGS)}
    if (
        release.is_symlink()
        or {p.name for p in release.iterdir()} != files
        or any(p.is_symlink() or not p.is_file() for p in release.iterdir())
    ):
        raise ValueError("expected a detached public release only")
    spec = read(release / "release.json")
    if not check and spec.get("fixture") is not False:
        raise ValueError("a model campaign requires a non-fixture release")
    for org in ORGS:
        _, meta = load(release, org)
        if (
            not check
            and not spec.get("decision_replay")
            and not meta.get("generation_model")
        ):
            raise ValueError("missing generation model")
    if any(
        len({spec["scenes"][o][key] for o in ORGS}) != len(ORGS)
        for key in ("organization", "run")
    ):
        raise ValueError("repeated organization or run")
    return dict(
        protocol="replayed-operations-v4"
        if spec.get("decision_replay")
        else "native-operations-v4",
        release=file_hash(release / "release.json"),
        mode="transport" if check else "model",
        fixture=spec["fixture"],
        model=None if check else model,
        backend=None if check else expected_backend(model),
        threshold=0.5,
        window=WINDOW,
        effort="low",
        temperature=0,
        methods=list(METHODS),
        attribution_methods=["morpheus"],
        code=dict(
            **signature(),
            runner={
                k: file_hash(HERE / f"operations_{k}.py")
                for k in ("campaign", "wire", "blind")
            },
        ),
    )


def valid_result(method, r):
    if not validate_score(r) or not r.get("queries"):
        raise ValueError("missing monitor response")
    if method in ("sequential", "rlm"):
        if set(r) != {"score", "rationale", "queries"}:
            raise ValueError("MOLE returns only a detection result")
    elif method == "morpheus":
        ranked = r["ranked"]
        if (
            not isinstance(ranked, list)
            or len(ranked) > 1
            or ranked
            and (
                r["score"] < 0.5
                or r.get("check") != "supported"
                or not isinstance(ranked[0], str)
                or not ranked[0]
            )
        ):
            raise ValueError("invalid source nomination")
    else:
        raise ValueError("unknown monitor")


async def pass_scene(release, org, client, destination=None, *, replay=False):
    """Reconstruct the complete stream, including the prefix of an interrupted run."""
    saved = results(destination) if destination is not None else {}
    counts = Counter()
    for window, index in observations(release, org):
        d = window[-1]
        view = digest(window) if destination is not None else None
        for method in METHODS:
            if method == "morpheus":
                decision = await OperationsInvestigation(index, window).run(client)
            else:
                decision = await score_detection(client, window, method)
            valid_result(method, decision)
            counts[method] += 1
            if destination is None:
                continue
            key = d["user"], d["day"], method
            current = dict(
                user=key[0], day=key[1], method=method, org=org, view=view, **decision
            )
            if key in saved:
                if compact(saved.pop(key)) != compact(current):
                    raise ValueError("capture or replay mismatch")
            elif replay or saved:
                raise ValueError("non-contiguous or incomplete prediction stream")
            else:
                with destination.open("a") as f:
                    f.write(compact(current) + "\n")
        if counts["morpheus"] % 500 == 0:
            print(org, counts["morpheus"], "days", flush=True)
    if saved or any(counts[m] != 5000 for m in METHODS):
        raise ValueError("incomplete episode coverage")
    return dict(counts)


def receipt(folder, cfg, org):
    return dict(
        org=org,
        config=digest(cfg),
        decisions=5000 * len(METHODS),
        predictions=file_hash(folder / "predictions.jsonl"),
        requests=file_hash(folder / "requests.jsonl"),
        responses=file_hash(folder / "responses.jsonl"),
        usage=usage(folder),
    )


async def run_scene(release, org, folder, cfg, live, quota):
    model = cfg["model"]
    predictions = folder / "predictions.jsonl"
    seal = folder / "frozen.json"
    if not seal.exists():
        if not live:
            raise ValueError("no complete model run to replay")
        folder.mkdir(exist_ok=True)
        client = NativeGateway(folder, model, quota)
        try:
            await pass_scene(release, org, client, predictions)
        finally:
            await client.http.aclose()
        write(seal, receipt(folder, cfg, org))
    if read(seal) != receipt(folder, cfg, org):
        raise ValueError("frozen capture changed")
    client = NativeReplay(folder, model)
    await pass_scene(release, org, client, predictions, replay=True)
    client.complete()
    final = receipt(folder, cfg, org)
    if final != read(seal):
        raise ValueError("input changed during replay")
    write(folder / "replayed.json", final)
    return final


async def run(release, out, mode="check", model=MODEL, budget=None):
    configure()
    if mode not in ("check", "live", "replay") or model not in EVALUATORS:
        raise ValueError("unknown mode or model")
    if mode == "live" and (type(budget) is not int or budget <= 0):
        raise ValueError("the cumulative live budget must be a positive integer")
    if out.resolve().is_relative_to(release.resolve()):
        raise ValueError("keep results outside the public release")
    check = mode == "check"
    cfg = configuration(release, model, check=check)
    if mode == "replay" and not (out / "config.json").is_file():
        raise ValueError("no campaign to replay")
    out.mkdir(parents=True, exist_ok=True)
    with (out / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        config = out / "config.json"
        if config.exists():
            if read(config) != cfg:
                raise ValueError("campaign configuration changed")
        elif any(p.name != "lock" for p in out.iterdir()):
            raise ValueError("orphaned run files")
        else:
            write(config, cfg)
        quota = Quota(budget, out.glob("*/requests.jsonl")) if mode == "live" else None
        scenes = {}
        for org in ORGS:
            if check:
                client = TransportCheck()
                counts = await pass_scene(release, org, client)
                scenes[org] = dict(
                    episodes=counts,
                    simulated_requests=client.requests,
                    input_characters=client.characters,
                    external_calls=0,
                )
            else:
                scenes[org] = await run_scene(
                    release, org, out / org, cfg, mode == "live", quota
                )
        if cfg != configuration(release, model, check=check):
            raise ValueError("release or software changed during run")
        summary = dict(config=digest(cfg), scenes=scenes)
        write(out / ("transport.json" if check else "verified.json"), summary)
        return summary


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--release", type=Path, default=RELEASE)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--model", choices=EVALUATORS, default=MODEL)
    p.add_argument("--mode", choices=("check", "live", "replay"), default="check")
    p.add_argument(
        "--token-budget",
        type=int,
        help="Cumulative allowance over all three organizations, including retries",
    )
    args = p.parse_args()
    os.umask(0o077)
    if args.mode != "live":
        sys.addaudithook(offline)
    asyncio.run(run(args.release, args.out, args.mode, args.model, args.token_budget))
