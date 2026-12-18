"""Verify the scoped source stage on the four controls and all six GLM pilot days."""

import argparse
import asyncio
import fcntl
import json
import os
from pathlib import Path

from . import behavior_source_probe as original, scoped_source
from .acceptance import read, require
from .audit import FORBIDDEN
from .behavior import PHASE, PROTOCOL as PARENT, SOURCE_PHASE
from .dataset import Corpus, OUT
from .gateway import Gateway, Quota
from .public import ORGS, SECRET, compact, digest, file_hash
from .run import Replay, code_hash, cohort, default_name
from .scoped_source import PROTOCOL, ScopedInvestigation
from .score import check_freeze
from .smoke_report import billing, load_rows
from .validate_tagged import sync

MODEL = original.MODEL
BASE = OUT / PROTOCOL
LIMIT = 100000


class SplitReplay:
    def __init__(self, source, prior):
        self.source = source
        self.prior = prior

    async def request(self, phase, system, data, valid, audit):
        if phase == PHASE:
            return await self.prior.request(phase, system, data, valid, audit)
        require(phase == SOURCE_PHASE, "unexpected phase")
        raw = compact(data)
        require(
            not FORBIDDEN.search(raw)
            and not SECRET.search(raw)
            and "corroborates" not in raw
            and "score" not in data["focal_day"],
            "unsafe source data",
        )
        return await self.source.request(phase, system, data, valid, audit)


def summarize(result):
    return dict(
        raw=[x["submitted"] for x in result["source_checks"]],
        dispositions=[x["disposition"] for x in result["source_checks"]],
        retained=[x["employee"] for x in result["candidates"]],
        explanation=result["review"]["behavior"]["source_rationale"],
        turns=[h for phase, h in result["queries"] if phase == SOURCE_PHASE],
    )


async def run(client, old):
    controls, pilot = [], {}
    for i, (first, second) in enumerate(original.CASES):
        db, window = original.competitors(original.FOLDER, first=first, second=second)
        inv = ScopedInvestigation(db, window)
        require(digest(inv.messages()) == old["plan"]["inputs"][i], "changed control")
        result = await inv.run(SplitReplay(client, original.SourceOnly(None)))
        controls.append(summarize(result))
    for org in ORGS:
        db = Corpus(org)
        folder = OUT / "pilot" / default_name(MODEL) / org
        try:
            previous = check_freeze(folder, db, True)
            require(
                read(folder / "config.json")["protocol"] == PARENT, "different parent"
            )
            replay = Replay(folder, MODEL)
            for user, day in cohort(db, True):
                inv = ScopedInvestigation(db, db.window(user, day))
                result = await inv.run(SplitReplay(client, replay))
                cached = previous[user, day, "morpheus"]
                for key in ("score", "citations", "rationale", "tools"):
                    require(result[key] == cached[key], "incident changed")
                require(
                    [q for q in result["queries"] if q[0] == PHASE]
                    == [q for q in cached["queries"] if q[0] == PHASE],
                    "incident request changed",
                )
                pilot[f"{org}/{day}"] = summarize(result)
        finally:
            db.con.close()
    require(len(pilot) == 6 and len(controls) == 4, "missing cases")
    return dict(controls=controls, historical=pilot)


async def execute(live=False):
    old = await original.execute()
    if live:
        BASE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (BASE / "lock").open("a" if live else "r") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        plan = dict(
            protocol=PROTOCOL,
            model=MODEL,
            parent=code_hash(),
            limit=LIMIT,
            controls=digest(old),
            pilot={
                o: file_hash(OUT / "pilot" / default_name(MODEL) / o / "frozen.json")
                for o in ORGS
            },
            implementation={
                p.name: file_hash(p)
                for p in [
                    Path(__file__),
                    Path(scoped_source.__file__),
                    Path(__file__).with_name("behavior_full_history.py"),
                    Path(__file__).with_name("behavior_audit.py"),
                ]
            },
            scope="Four scripted-alert controls and six frozen incident judgments, source only. No labels, no model selection.",
        )
        if live:
            sync(BASE / "plan.json", plan)
        require(read(BASE / "plan.json") == plan, "changed plan")
        path = BASE / "decisions.json"
        if live and not path.exists():
            require(not (BASE / "summary.json").exists(), "missing decisions")
            gateway = Gateway(BASE, MODEL, Quota(LIMIT, BASE.glob("requests.jsonl")))
            try:
                sync(path, await run(gateway, old))
            finally:
                await gateway.http.aclose()
        saved = read(path)
        require(saved == await run(Replay(BASE, MODEL), old), "different decisions")
        keys = [
            k
            for case in saved["controls"] + list(saved["historical"].values())
            for k in case["turns"]
        ]
        calls = load_rows(BASE / "requests.jsonl")
        replies = load_rows(BASE / "responses.jsonl")
        accepted = [q for q in calls if q.get("valid")]
        require(
            keys == [q["hash"] for q in accepted] == [q["hash"] for q in replies]
            and all(
                q["http"] == 200
                and q["backend"] == q["model"] == MODEL
                and q["phase"] == SOURCE_PHASE
                for q in accepted
            )
            and [q["request_hash"] for q in accepted]
            == [q["request_hash"] for q in replies],
            "source replay mismatch",
        )
        report = dict(
            plan=plan,
            **saved,
            billing=billing(BASE),
            hashes={
                n: file_hash(BASE / n)
                for n in ("decisions.json", "requests.jsonl", "responses.jsonl")
            },
        )
        if live:
            sync(BASE / "summary.json", report)
        require(read(BASE / "summary.json") == report, "changed report")
        return report


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--live", action="store_true")
    os.umask(0o077)
    print(json.dumps(asyncio.run(execute(cli.parse_args().live)), indent=2))
