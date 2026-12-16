"""Offline-only exact replay. A cache miss is an error. No credentials or network client."""

import asyncio
import json
from collections import Counter, defaultdict
from project import OUT, RUNS, digest
from monitors import attribute, mole_user
from evidence import day_view, load_world
from client import WIRE

MAIN = OUT / "main"


class Recorded:
    def __init__(self):
        self.cache = {
            r["hash"]: r for r in map(json.loads, (MAIN / "responses.jsonl").open())
        }
        self.model = json.loads((MAIN / "config.json").read_text())["model"]
        self.lookups = Counter()

    async def request(self, phase, system, data, valid, audit):
        key = digest([self.model, "low", 0, phase, WIRE + system, data])
        record = self.cache[key]
        assert record["input"] == data and record["phase"] == phase
        assert valid(record["result"])
        self.lookups[key] += 1
        audit.append([phase, key])
        return record["result"]


async def main():
    g = Recorded()
    report = {}
    for org in RUNS:
        days, index = load_world(org)
        by_user = defaultdict(list)
        for d in days:
            by_user[d["user"]].append(d)
        assert len(by_user) == 100 and all(len(v) == 50 for v in by_user.values())
        report[org] = {}
        for method in ("sequential", "rlm", "attribution"):
            source = MAIN / f"{org}.{method}.jsonl"
            saved = {r["key"]: r for r in map(json.loads, source.open())}
            assert len(saved) == 5000

            def verify(d, result):
                row = saved.pop(d["key"])
                assert row["input_sha"] == digest(d) and row["ledger_sha"] == digest(
                    day_view(d)
                )
                for k, v in result.items():
                    assert row[k] == v, (org, d["key"], method, k)

            if method == "attribution":
                for d in days:
                    verify(d, await attribute(g, d, index))
            else:
                for group in by_user.values():
                    await mole_user(g, group, method, verify)
            assert not saved
            report[org][method] = len(days)
            print(org, method, len(days), "identical", flush=True)
    report.update(
        logical_items=sum(g.lookups.values()),
        distinct_items=len(g.lookups),
        unused=len(set(g.cache) - set(g.lookups)),
    )
    (MAIN / "replay.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    asyncio.run(main())
