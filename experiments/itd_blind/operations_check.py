"""Exhaustively exercise the three native transports offline. Never score fixture answers."""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter, defaultdict, deque
from itertools import groupby
import sys
from pathlib import Path

from .monitors import configure
from .operations_agent import OperationsInvestigation
from .operations_experiment import _inputs, _stream, source_digest
from .operations_generate import BASE, offline
from .operations_mole import METHODS, score_detection
from .operations_view import EditorIndex
from .public import HERE, ORGS, WINDOW, compact, file_hash, write
from .run import code_hash


class TransportCheck:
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
        if phase.endswith(".summary"):
            result = {"summary": "OFFLINE_TRANSPORT_ONLY"}
        elif phase.endswith(".rlm") and data["latest"] is None:
            result = {"cmd": "DAY " + data["available_dates"][-1]}
        else:
            result = {"score": 0.0, "rationale": "OFFLINE_TRANSPORT_ONLY"}
            if phase.endswith(".rlm"):
                result.update(cmd="FINAL")
            elif phase.startswith("operations-agent"):
                result.update(source=None)
        if not valid(result):
            raise RuntimeError("incompatible offline response")
        return result


def signature():
    return dict(
        archive=code_hash(),
        local=source_digest(),
        adapter={
            f: file_hash(HERE / f"operations_{f}.py")
            for f in ("agent", "mole", "check", "compact")
        },
    )


async def check(root, phase, org):
    initial = signature()
    path, people, manifest, n = _inputs(root / phase, org, phase)
    index = EditorIndex(org, manifest["organization_id"])
    saved = defaultdict(lambda: deque(maxlen=WINDOW))
    counts, client = Counter(), TransportCheck()
    for d, items in groupby(_stream(path, manifest), lambda x: x["day"]):
        days = list(items)
        if len(days) != 100 or {r["user"] for r in days} != people:
            raise ValueError("incomplete date")
        for day in days:
            index.ingest(day)
        for day in days:
            saved[day["user"]].append(day)
            window = list(saved[day["user"]])
            for method in METHODS:
                result = await score_detection(client, window, method)
                if set(result) != {"score", "rationale", "queries"}:
                    raise ValueError("MOLE must be detection-only")
                counts[method] += 1
            inv = OperationsInvestigation(index, window)
            result = await inv.run(client)
            if result["ranked"]:
                raise ValueError("fabricated attribution")
            counts["morpheus"] += 1
            counts["visible_editions"] += len(inv.edits)
        if (d + 1) % 5 == 0:
            print(org, d + 1, dict(counts), flush=True)
    if any(counts[k] != n for k in (*METHODS, "morpheus")):
        raise ValueError("incomplete transport verification")
    if initial != signature():
        raise ValueError("source changed while exercising monitors")
    report = dict(
        code=initial,
        purpose="Transport only. No model predictions, labels, or detection metrics.",
        org=org,
        phase=phase,
        run=manifest["run_id"],
        counts=counts,
        external_calls=0,
        requests=client.requests,
        characters=client.characters,
        max_characters=client.longest,
        multi_page_rlm_days=client.paged_days,
        public_dataset_sha256=manifest["person_day_dataset"]["sha256"],
    )
    write(root / phase / org / "transport-v2.json", report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=BASE)
    parser.add_argument(
        "--phase", choices=("development", "verification"), required=True
    )
    parser.add_argument("--org", choices=ORGS, required=True)
    args = parser.parse_args()
    sys.addaudithook(offline)
    configure()
    asyncio.run(check(args.root, args.phase, args.org))
