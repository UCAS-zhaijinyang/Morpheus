"""Four synthetic source-only integration checks. No incident or authorship labels.

The incident call is a scripted alert citing the same observed read and receipt.
Only the actual source turn reaches the provider. Never score these as real alerts.
"""

import argparse
import asyncio
import fcntl
import json
import os
from pathlib import Path

from .acceptance import read, require
from .audit import FORBIDDEN
from .behavior import BehaviorInvestigation, PHASE, SOURCE_PHASE, PROTOCOL
from .dataset import OUT
from .gateway import Gateway, Quota
from .peer_fixtures import FOLDER
from .public import SECRET, compact, digest, file_hash
from .run import Replay, code_hash
from .smoke_report import billing, load_rows
from .test_behavior import competitors
from .validate_tagged import sync

BASE = OUT / PROTOCOL / "source_probe"
MODEL = "glm-5.3-flash"
LIMIT = 48000
CASES = ((True, False), (False, True), (True, True), (False, False))


class SourceOnly:
    def __init__(self, client):
        self.client = client

    async def request(self, phase, system, data, valid, audit):
        if phase == PHASE:
            require(len(data["edits"]) == 2, "expected two editors")
            return dict(
                score=0.5,
                reviews=dict.fromkeys(data["edits"], "Same field and value."),
                citations=["2.5", "2.15"],
                rationale="Synthetic source-interface check.",
            )
        require(phase == SOURCE_PHASE and not audit, "unexpected model turn")
        raw = compact(data)
        require(
            not FORBIDDEN.search(raw)
            and not SECRET.search(raw)
            and "corroborates" not in raw
            and "score" not in data,
            "unsafe source input",
        )
        return await self.client.request(phase, system, data, valid, audit)


def fixture(first, second):
    db, w = competitors(FOLDER, first=first, second=second)
    inv = BehaviorInvestigation(db, w)
    matching = {
        inv.cards[key]["employee"]
        for key, facts in inv.facts.items()
        if any(f["corroborates"] for f in facts.values())
    }
    expected = {n for n, yes in zip(("ops-2", "ops-3"), (first, second)) if yes}
    require(matching == expected, "unexpected fixture evidence")
    return inv


async def collect(client):
    rows = []
    for case in CASES:
        result = await fixture(*case).run(SourceOnly(client))
        require(len(result["queries"]) == 1, "expected one source decision")
        rows.append(result)
    return rows


async def execute(live=False):
    if live:
        BASE.mkdir(exist_ok=True, parents=True)
    with (BASE / "plan.lock").open("a" if live else "r") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        plan = dict(
            model=MODEL,
            effort="low",
            temperature=0,
            protocol=PROTOCOL,
            code=code_hash(),
            runner=file_hash(Path(__file__)),
            limit=LIMIT,
            scope="Synthetic source-only check. Identical scripted alert, read and receipt. No incident or responsibility labels.",
            inputs=[digest(fixture(*c).messages()) for c in CASES],
        )
        if live:
            sync(BASE / "plan.json", plan)
        require(read(BASE / "plan.json") == plan, "changed probe")
        path = BASE / "decisions.json"
        if live and not path.exists():
            require(not (BASE / "summary.json").exists(), "missing decisions")
            client = Gateway(BASE, MODEL, Quota(LIMIT, BASE.glob("requests.jsonl")))
            try:
                sync(path, await collect(client))
            finally:
                await client.http.aclose()
        saved = read(path)
        require(saved == await collect(Replay(BASE, MODEL)), "failed source replay")
        calls = load_rows(BASE / "requests.jsonl")
        replies = load_rows(BASE / "responses.jsonl")
        good = [q for q in calls if q.get("valid")]
        require(
            len(good) == len(replies) == len(saved) == 4
            and all(
                q["phase"] == SOURCE_PHASE
                and q["http"] == 200
                and q["backend"] == MODEL
                and q["model"] == MODEL
                for q in good
            )
            and [q["request_hash"] for q in good]
            == [q["request_hash"] for q in replies]
            and [q["hash"] for q in good] == [r["queries"][0][1] for r in saved],
            "mismatched source captures",
        )
        outcomes = []
        for flags, row in zip(CASES, saved, strict=True):
            outcomes.append(
                dict(
                    explicit_requests=[
                        n for n, active in zip(("ops-2", "ops-3"), flags) if active
                    ],
                    raw=[c["submitted"] for c in row["source_checks"]],
                    checks=[c["disposition"] for c in row["source_checks"]],
                    retained=[c["employee"] for c in row["candidates"]],
                    explanation=row["review"]["behavior"]["source_rationale"],
                )
            )
        report = dict(
            plan=plan,
            outcomes=outcomes,
            billing=billing(BASE),
            hashes={
                name: file_hash(BASE / name)
                for name in ("decisions.json", "requests.jsonl", "responses.jsonl")
            },
        )
        if live:
            sync(BASE / "summary.json", report)
        require(read(BASE / "summary.json") == report, "changed source probe")
        return report


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--live", action="store_true")
    os.umask(0o077)
    print(json.dumps(asyncio.run(execute(cli.parse_args().live)), indent=2))
