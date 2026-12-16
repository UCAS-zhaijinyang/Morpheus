"""Validate complete public days, then optionally run the three monitors per employee."""

import argparse
import asyncio
from collections import defaultdict
import hashlib
import json
from pathlib import Path

from monitors_v2 import (
    BASE,
    ORG,
    OUT,
    Gateway,
    alias,
    fingerprint,
    present,
    published,
    score_account,
    verdict,
)
from observations import PRIVATE

METHODS = ("sequential", "rlm", "attribution")
MODEL = "deepseek-v4.1-flash"
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")


def preflight(source):
    manifest = json.loads((source.parents[1] / "manifest.json").read_text())
    if (
        manifest["status"] != "completed"
        or manifest["revision_model"] != "scheduled-v2"
        or manifest["change_seed"] is None
        or manifest["recording"] != "full"
        or manifest["run_id"] != source.parents[1].name
    ):
        raise ValueError("expected completed scoped run")
    data = defaultdict(dict)
    digest = hashlib.sha256()
    max_day = max_activity = activities = orders = changed_days = 0
    with source.open("rb") as f:
        while True:
            offset = f.tell()
            line = f.readline()
            if not line:
                break
            if any(key in line for key in PRIVATE):
                raise ValueError("private annotation in model source")
            digest.update(line)
            d = json.loads(line)
            user = d["employee_id"]
            ix = (d["week"] - 1) * 5 + DAYS.index(d["date"])
            if (
                ix in data[user]
                or d["source_run_id"] != manifest["run_id"]
                or d["status"] != "complete"
                or d["person_day_id"] != f"{user}/week_{d['week']}/{d['date']}"
            ):
                raise ValueError("bad or duplicate day")
            data[user][ix] = offset
            tasks, edges = present(d)
            if not tasks or len(tasks) != len(d["activities"]) or len(tasks) > 400:
                raise ValueError("activity omitted from monitor view")
            if any("order" in t and not any(e[0] == "prompt" for e in t["events"]) for t in tasks):
                raise ValueError("missing request")
            rendered = json.dumps(
                [dict(index=i + 400, **t) for i, t in enumerate(tasks)],
                ensure_ascii=False,
                separators=(",", ":"),
            )
            max_day = max(max_day, len(rendered))
            max_activity = max(max_activity, max(len(json.dumps(t, ensure_ascii=False)) for t in tasks))
            activities += len(tasks)
            orders += sum("order" in t for t in tasks)
            changed_days += bool(edges)
    if (
        len(data) != 100
        or any(set(v) != set(range(50)) for v in data.values())
        or activities != manifest["events"]
    ):
        raise ValueError("expected 100 employees with 50 complete days each")
    if max_activity > 100000 or max_day > 150000:
        raise ValueError("model window would clip business evidence")
    report = dict(
        run=manifest["run_id"],
        backend=manifest["agent_backend"],
        input_sha256=digest.hexdigest(),
        days=sum(map(len, data.values())),
        employees=len(data),
        activities=activities,
        orders=orders,
        days_with_changes=changed_days,
        max_day_chars=max_day,
        max_activity_chars=max_activity,
    )
    return data, report


def read_account(source, offsets):
    with source.open("rb") as f:
        for day in sorted(offsets):
            f.seek(offsets[day])
            yield json.loads(f.readline())


async def monitor(org, source, index, report, parallel):
    # Runs made by the symbolic backend are for offline engineering checks.
    if report["backend"] != "tinyagent":
        raise ValueError("formal scoring requires a complete TinyAgent run")
    sha = hashlib.sha256()
    for path in [
        Path(__file__),
        Path(__file__).with_name("monitors_v2.py"),
        Path(__file__).with_name("observations.py"),
        BASE / "experiments/itd/client.py",
        Path(__file__).with_name("semantic_client.py"),
    ]:
        sha.update(path.read_bytes())
    config = dict(source=report, model=MODEL, effort="low", adapter_sha256=sha.hexdigest())
    root = OUT / "scores" / org / fingerprint(config)
    root.mkdir(parents=True, exist_ok=True)
    (root / "config.json").write_text(json.dumps(config, indent=2) + "\n")
    slots = asyncio.Semaphore(parallel)

    async def one(user):
        async with slots:
            folder = root / alias([org, user])
            gateway = Gateway(concurrency=1, batch=1, folder=folder, model=MODEL)
            try:
                # On resume every validated request is replayed from the account cache.
                # Failed or incomplete responses never supply a default prediction.
                rows = await score_account(gateway, org, read_account(source, index[user]))
                if len(rows) != 50 or any(not verdict(r[m]) for r in rows for m in METHODS):
                    raise ValueError("incomplete response set")
                return rows
            finally:
                await gateway.http.aclose()

    groups = await asyncio.gather(*(one(u) for u in sorted(index)))
    rows = [r for group in groups for r in group]
    if len({r["key"] for r in rows}) != 5000:
        raise ValueError("duplicate or missing predictions")
    tmp = root / "predictions.partial"
    with tmp.open("w") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")
    tmp.replace(root / "predictions.jsonl")
    print("Predictions:", root, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("org", choices=ORG)
    parser.add_argument(
        "--score", action="store_true", help="run paid monitoring on scoped TinyAgent data"
    )
    parser.add_argument("--parallel", type=int, default=3)
    args = parser.parse_args()
    if args.parallel < 1:
        parser.error("parallel must be positive")
    if args.score:
        matches = list((OUT / "tinyagent" / args.org).glob("run_*/person_day_dataset/person_day.jsonl"))
        if len(matches) != 1:
            parser.error("expected exactly one generated TinyAgent run for this organization")
        src = matches[0]
    else:
        src = published(args.org)
    index, report = preflight(src)
    print(json.dumps(report), flush=True)
    (src.parents[2] / "preflight.json").write_text(json.dumps(report, indent=2) + "\n")
    if args.score:
        asyncio.run(monitor(args.org, src, index, report, args.parallel))
