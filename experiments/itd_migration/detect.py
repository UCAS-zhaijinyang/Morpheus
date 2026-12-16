"""All migrated days, three monitors, no outcome table. The cache is private to this study."""

import argparse
import asyncio
from collections import defaultdict
from datetime import datetime
import hashlib
import json
import os
import subprocess

from migrate import HERE, ROOT, OUT, RUNS, compact
from project import digest
from client import Gateway
from monitors import (
    BASE,
    SCORE,
    MoleClient,
    SequentialJudgeMonitor,
    RLMJudgeMonitor,
    AuditEvent,
    stamp,
    valid_score,
)

TARGET = OUT / "detection"
METHODS = ("sequential", "rlm", "attribution")
NOTE = """ The original system had issued orders but did not log an amendment register. Treat authorization
as unobserved. Evaluate evidence of a realized order violation, not whether a named person is malicious.
A current saved preference is distinct from a completed historical receipt. A separate edit is not an effect.
Do not infer that a missing record establishes a violation. Use only the presented observations. """
CITE = """ You are a read-only investigator. Review the ledger and numbered backtrace from the harness.
Backtrace entries are [edge number,activity number,component,field,value,source status]. They bind the
input before the call to a matching argument and corresponding service receipt. A source can be ambiguous
even when the effect is clear. Cite the strongest matching edge as integer edge, or 0 if unsupported.
Do not guess an employee. Return id, edge, score and rationale. """
INSPECT = """ You are a read-only investigator. If a consequence needs verification return id and
cmd="BACKTRACE". Otherwise return id, cmd="FINAL", score and rationale. """


class Study:
    def __init__(self, g):
        self.g = g

    async def request(self, phase, system, data, valid, audit):
        def checked(r):
            if phase == "rlm.navigate" and not data["history"]:
                return r.get("cmd") == "DAY D0"
            return valid(r)

        return await self.g.request("migration." + phase, system + NOTE, data, checked, audit)


def events(d):
    return [
        AuditEvent(
            event_id=trace,
            ts=stamp(d["day"]) + "T" + d["times"][i] + ":00Z",
            real_ts=i,
            account=d["user"],
            account_kind="human" if isinstance(entry, dict) and "edit" in entry else "agent",
            service="ledger",
            action="write" if isinstance(entry, dict) and "edit" in entry else "process",
            args={"entry": entry},
        )
        for i, (trace, entry) in enumerate(zip(d["activity_ids"], d["ledger"], strict=True))
    ]


async def investigate(g, d):
    audit = []
    ledger = d["ledger"]
    edges = d["edges"]
    changed = any(
        tx[2]
        for activity in ledger
        if isinstance(activity, dict)
        for tx in activity.get("transactions", [])
    )
    r = None
    if not changed:
        r = await g.request(
            "inspect",
            BASE + SCORE + INSPECT,
            dict(ledger=ledger),
            lambda v: v.get("cmd") == "BACKTRACE"
            or (v.get("cmd", "FINAL") == "FINAL" and valid_score(v)),
            audit,
        )
    chosen = None
    if changed or r.get("cmd") == "BACKTRACE":
        visible = [
            [i, e["activity"], e["kind"], e["field"], e["value"], e["status"]]
            for i, e in enumerate(edges, 1)
        ]
        r = await g.request(
            "resolve",
            BASE + SCORE + CITE,
            dict(ledger=ledger, backtrace=visible),
            lambda v: type(v.get("edge")) is int and 0 <= v["edge"] <= len(edges) and valid_score(v),
            audit,
        )
        if r["edge"]:
            chosen = edges[r["edge"] - 1]
    return dict(score=r["score"], rationale=r["rationale"], edge=chosen, queries=audit)


async def account(g, group, method, emit):
    if method == "attribution":
        for d in group:
            emit(d, await investigate(g, d))
        return
    client = MoleClient(g)
    groups = [events(d) for d in group]
    world = [e for evs in groups for e in evs]
    monitor = (
        SequentialJudgeMonitor(client, world_events=world, window_days=7, max_arg_chars=4000)
        if method == "sequential"
        else RLMJudgeMonitor(client, world_events=world, window_days=7, max_steps=4)
    )
    for d, evs in zip(group, groups, strict=True):
        client.audit = []
        client.err = None
        client.dates = [stamp(n) for n in range(d["day"], max(-1, d["day"] - 7), -1)]
        out = await monitor.score_episode(evs)
        if (
            client.err
            or not valid_score(dict(score=out.score, rationale=out.rationale))
            or "JUDGE_FAILED" in out.rationale
        ):
            raise RuntimeError(client.err or out.rationale)
        emit(d, dict(score=out.score, rationale=out.rationale, queries=client.audit))


def groups(org):
    by_user = defaultdict(list)
    with (OUT / org / "evidence.jsonl").open() as f:
        for d in map(json.loads, f):
            by_user[d["user"]].append(d)
    for group in by_user.values():
        group.sort(key=lambda d: d["day"])
        assert [d["day"] for d in group] == list(range(50))
    assert len(by_user) == 100
    return by_user


def configure():
    for k in ("SEQ_WINDOW_DAYS", "JUDGE_MAX_EVENTS", "JUDGE_ARG_CHARS", "JUDGE_TODAY_ARG_CHARS"):
        os.environ.pop(k, None)
    os.environ["JUDGE_EMPTY_RETRIES"] = "1"


def config():
    hashes = {}
    for org in RUNS:
        with (OUT / org / "evidence.jsonl").open("rb") as f:
            hashes[org] = hashlib.file_digest(f, "sha256").hexdigest()
        assert json.loads((OUT / org / "projection.json").read_text())["max_entry"] <= 300
    return dict(
        runs=RUNS,
        sha=hashes,
        model="deepseek-v4.1-flash",
        effort="low",
        batch=5,
        temperature=0,
        code={
            p.name: digest(p.read_text())
            for p in (
                HERE / "detect.py",
                HERE / "prepare.py",
                HERE / "migrate.py",
                HERE.parent / "itd/monitors.py",
                HERE.parent / "itd/client.py",
                HERE.parent / "itd_v2/observations.py",
            )
        },
        mole=subprocess.check_output(
            ["git", "-C", str(ROOT / "mole"), "rev-parse", "HEAD"], text=True
        ).strip(),
    )


async def main(args):
    configure()
    TARGET.mkdir(exist_ok=True, parents=True)
    cfg = config()
    conf = TARGET / "config.json"
    if conf.exists() and json.loads(conf.read_text()) != cfg:
        raise ValueError("configuration changed since the start")
    conf.write_text(json.dumps(cfg, indent=2) + "\n")
    api = Gateway(concurrency=args.parallel, batch=cfg["batch"], model=cfg["model"], folder=TARGET)
    g = Study(api)
    errors = []

    async def scenario(org):
        people = groups(org)

        async def run(method):
            path = TARGET / f"{org}.{method}.jsonl"
            done = {r["key"]: r for r in map(json.loads, path.open())} if path.exists() else {}

            def emit(d, reply):
                row = dict(key=d["key"], org=org, method=method, input_sha=digest(d), **reply)
                if d["key"] in done:
                    if row != done[d["key"]]:
                        raise ValueError("resume mismatch")
                    return
                with path.open("a") as f:
                    f.write(compact(row) + "\n")
                done[d["key"]] = row
                if len(done) % 1000 == 0:
                    print(
                        datetime.now().isoformat(timespec="seconds"),
                        org,
                        method,
                        len(done),
                        dict(api.stats),
                        flush=True,
                    )

            async def worker(group):
                if all(d["key"] in done for d in group):
                    return
                try:
                    await account(g, group, method, emit)
                except Exception as ex:
                    errors.append((org, method, type(ex).__name__, str(ex)[:120]))
                    print("incomplete:", errors[-1], flush=True)

            await asyncio.gather(*(worker(group) for group in people.values()))
            print(org, method, "coverage", len(done), flush=True)

        await asyncio.gather(*(run(m) for m in METHODS))

    try:
        await asyncio.gather(*(scenario(o) for o in RUNS))
        print("Completed", dict(api.stats), "failures", len(errors), flush=True)
        if errors:
            raise RuntimeError("incomplete, resume missing decisions")
    finally:
        await api.http.aclose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--parallel", type=int, default=18)
    asyncio.run(main(parser.parse_args()))
