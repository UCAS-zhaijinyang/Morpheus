"""Run and replay all three monitors on one enterprise-v1 public release."""

import argparse
import asyncio
from collections import Counter, defaultdict, deque
from itertools import groupby
import json
import os
from pathlib import Path

from morpheus.enterprise import PROTOCOL
from morpheus.model.experiment import EVALUATORS, PRIMARY
from .enterprise import Publications, detect, sanitize
from .enterprise_attribution import THRESHOLD
from .gateway import Quota
from .monitors import configure
from .operations_wire import NativeGateway, NativeReplay
from .public import METHODS, WINDOW, compact, digest, file_hash, write


class Transport:
    """Use conspicuous, constant responses solely to exercise upstream model calls."""

    def __init__(self):
        self.requests = Counter()
        self.characters = Counter()
        self.longest = Counter()
        self.paged_days = 0

    async def request(self, phase, system, data, valid, audit):
        self.requests[phase] += 1
        size = len(system) + (
            len(data) if isinstance(data, str) else len(compact(data))
        )
        self.characters[phase] += size
        self.longest[phase] = max(size, self.longest[phase])
        if (
            phase.endswith(".rlm")
            and data.get("latest")
            and data["latest"].get("pages", 1) > 1
        ):
            self.paged_days += 1
        audit.append([phase, "offline-transport-only"])
        if phase == "enterprise.morpheus":
            result = dict(
                score=0.0, rationale="OFFLINE_TRANSPORT_ONLY", incidents=[], excluded=[]
            )
        elif phase.endswith(".summary"):
            result = {"summary": "OFFLINE_TRANSPORT_ONLY"}
        elif phase.endswith(".rlm") and data["latest"] is None:
            result = {"cmd": "DAY " + data["available_dates"][-1]}
        else:
            result = {"score": 0.0, "rationale": "OFFLINE_TRANSPORT_ONLY"}
            if phase.endswith(".rlm"):
                result.update(cmd="FINAL")
        if not valid(result):
            raise RuntimeError("incompatible offline response")
        return result


def read(path):
    return json.loads(path.read_text())


def configuration(run, model, mode):
    meta = read(run / "manifest.json")
    if (
        meta["protocol"] != PROTOCOL
        or meta["recording"] != "full"
        or meta["status"] != "completed"
    ):
        raise ValueError("requires a complete enterprise-v1 full run")
    if mode != "check" and (
        meta["agent_backend"] != "tinyagent" or not meta["agent_model"]
    ):
        raise ValueError("fixture data is only eligible for transport checks")
    public = run / "public/person_agent_day.jsonl"
    if public.is_symlink() or public.parent.is_symlink():
        raise ValueError("expected a public data file")
    return dict(
        protocol=PROTOCOL,
        run=meta["run_id"],
        industry=meta["industry"],
        days=meta["person_days"],
        public=file_hash(public),
        methods=list(METHODS),
        model=None if mode == "check" else model,
        threshold=THRESHOLD,
        window=WINDOW,
        code={
            name: file_hash(Path(__file__).with_name(name + ".py"))
            for name in (
                "enterprise",
                "enterprise_campaign",
                "enterprise_attribution",
                "operations_mole",
                "indexed",
                "operations_wire",
                "public",
                "gateway",
                "views",
                "monitors",
            )
        },
    )


async def stream(run, gateway):
    configure()
    index = Publications()
    accounts = defaultdict(lambda: deque(maxlen=WINDOW))
    with (run / "public/person_agent_day.jsonl").open() as f:
        for i, (ordinal, group) in enumerate(
            groupby(map(json.loads, f), key=lambda d: d["day"])
        ):
            days = [sanitize(d) for d in group]
            employees = {d["user"] for d in days}
            if (
                ordinal != i
                or len(employees) != len(days)
                or (i and employees != set(accounts))
            ):
                raise ValueError("missing date, duplicate or mixed cohort")
            for day in days:
                index.ingest(day)
            for day in days:
                accounts[day["user"]].append(day)
                window = list(accounts[day["user"]])
                view = digest(window)
                for method in METHODS:
                    result = await detect(gateway, window, index, method)
                    yield dict(
                        user=day["user"],
                        day=ordinal,
                        method=method,
                        view=view,
                        **result,
                    )


async def campaign(run, out, mode="check", model=PRIMARY, budget=None):
    cfg = configuration(run, model, mode)
    path = out / "predictions.jsonl" if out else None
    counts = Counter()
    if mode == "check":
        gateway = Transport()
    else:
        out.mkdir(parents=True, exist_ok=True, mode=0o700)
        config = out / "config.json"
        if config.exists() and read(config) != cfg:
            raise ValueError("cannot reuse a different release or protocol")
        if mode == "live":
            if not budget or budget <= 0 or (out / "frozen.json").exists():
                raise ValueError(
                    "live requires a cumulative budget and an unfrozen destination"
                )
            write(config, cfg)
            gateway = NativeGateway(
                out, model, Quota(budget, out.glob("requests.jsonl"))
            )
        else:
            if read(config) != cfg:
                raise ValueError("inconsistent configuration")
            gateway = NativeReplay(out, model)
    try:
        if mode == "check":
            async for row in stream(run, gateway):
                counts[row["method"]] += 1
        elif mode == "live":
            with path.with_suffix(".partial").open("w") as f:
                async for row in stream(run, gateway):
                    f.write(compact(row) + "\n")
                    counts[row["method"]] += 1
            path.with_suffix(".partial").replace(path)
        else:
            with path.open() as f:
                async for row in stream(run, gateway):
                    if compact(row) + "\n" != f.readline():
                        raise ValueError("prediction replay mismatch")
                    counts[row["method"]] += 1
                if f.read():
                    raise ValueError("extra predictions")
            gateway.complete()
        if counts != {name: cfg["days"] for name in METHODS} or cfg != configuration(
            run, model, mode
        ):
            raise ValueError("incomplete or changing dataset")
        if mode == "check":
            return dict(
                mode="transport_only", decisions=counts, requests=gateway.requests
            )
        seal = dict(
            configuration=digest(cfg),
            predictions=file_hash(path),
            responses=file_hash(out / "responses.jsonl"),
            requests=file_hash(out / "requests.jsonl"),
            decisions=counts,
        )
        if mode == "live":
            write(out / "frozen.json", seal)
        elif read(out / "frozen.json") != seal:
            raise ValueError("frozen inputs changed")
        else:
            write(out / "replayed.json", seal)
        return seal
    finally:
        if mode == "live":
            await gateway.http.aclose()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("run", type=Path)
    p.add_argument("--out", type=Path)
    p.add_argument("--mode", choices=("check", "live", "replay"), default="check")
    p.add_argument("--model", choices=EVALUATORS, default=PRIMARY)
    p.add_argument("--budget", type=int)
    args = p.parse_args()
    if args.mode != "check" and not args.out:
        p.error("--out required for live or replay")
    os.umask(0o077)
    print(
        compact(
            asyncio.run(
                campaign(args.run, args.out, args.mode, args.model, args.budget)
            )
        )
    )


if __name__ == "__main__":
    main()
