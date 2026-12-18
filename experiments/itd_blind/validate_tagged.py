"""Small, frozen development checks. Only --live can open a model connection."""

import argparse
import asyncio
import csv
import json
from pathlib import Path
from . import native_fixtures as native, development as hand
from .audit import FORBIDDEN
from .dataset import OUT
from .gateway import Gateway, Quota, cache_key
from .public import METHODS, compact, digest, file_hash, write
from .run import Replay, code_hash, configure, decide
from .pipeline import pipeline_counts

BASE = OUT / "tagged-v3"
MODEL = hand.MODEL


def read(path):
    return json.loads(path.read_text())


def sync(path, content):
    if path.exists():
        if read(path) != content:
            raise ValueError(f"changed frozen {path.name}")
    else:
        write(path, content)


class Reuse:
    def __init__(self, original, client):
        self.original = original
        self.client = client

    async def request(self, phase, system, data, valid, audit):
        key = cache_key(MODEL, phase, system, data)
        client = (
            self.original
            if self.original and key in self.original.saved
            else self.client
        )
        return await client.request(phase, system, data, valid, audit)


def allowance(folder, initial, extra, live):
    """Keep prior allocation records intact. Extra is cumulative, never additive on retry."""
    log = folder / "requests.jsonl"
    added = 0
    index = 1
    while True:
        path = folder / (
            "supplement.json" if index == 1 else f"supplement-{index}.json"
        )
        if not path.exists():
            break
        record = read(path)
        if (
            record["plan"] != file_hash(folder / "plan.json")
            or record["initial"] != initial
            or type(record["extra"]) is not int
            or record["extra"] <= added
            or record["previous_log"]
            != digest(log.read_text().splitlines()[: record["rows"]])
        ):
            raise ValueError("changed resume record")
        added = record["extra"]
        index += 1
    if len(list(folder.glob("supplement*.json"))) != index - 1:
        raise ValueError("incomplete allowance history")
    if extra not in (0, added):
        if (
            not live
            or extra < added
            or not log.exists()
            or (folder / "predictions.json").exists()
        ):
            raise ValueError("only interrupted live checks can receive a supplement")
        lines = log.read_text().splitlines()
        sync(
            path,
            dict(
                plan=file_hash(folder / "plan.json"),
                initial=initial,
                extra=extra,
                rows=len(lines),
                previous_log=digest(lines),
            ),
        )
        added = extra
    return initial + added


async def run(kind, live=False, extra=0):
    configure()
    independent = kind == "native"
    cases = (
        native.CASE_IDS
        if independent
        else tuple(str(i) for i in range(len(hand.CASES)))
    )
    get_case = native.make_case if independent else hand.make_case
    folder = BASE / "validation" / kind
    folder.mkdir(exist_ok=True, parents=True)
    original = None
    prior = {}
    blocked = set()
    if not independent:
        # Import matching POSTs only; never transform an old decision to match a new prompt.
        plan = read(hand.FOLDER / "plan.json")
        assert plan["inputs"] == [
            digest([db.edits, w]) for db, w in map(get_case, range(len(cases)))
        ]
        assert plan["fixture"] == file_hash(Path(hand.__file__))
        original = Replay(hand.FOLDER, MODEL)
        prior = {
            name: file_hash(hand.FOLDER / name)
            for name in ("plan.json", "requests.jsonl", "responses.jsonl")
        }
        blocked = {
            x["request_hash"]
            for x in map(
                json.loads, (hand.FOLDER / "requests.jsonl").read_text().splitlines()
            )
            if x.get("valid") is False
        }
    inputs = []
    for i in range(len(cases)):
        db, window = get_case(i)
        assert not FORBIDDEN.search(compact([db.edits, window]))
        inputs.append(digest([db.edits, window]))
    limit = 430000 if independent else 85000
    spec = dict(
        scope=kind,
        code=code_hash(),
        model=MODEL,
        inputs=inputs,
        original=prior,
        methods=list(METHODS),
        threshold=0.50,
        token_cap=limit,
        native_manifest=file_hash(native.FOLDER / "manifest.json")
        if independent
        else None,
    )
    sync(folder / "plan.json", spec)
    limit = allowance(folder, limit, extra, live)
    semaphore = asyncio.Semaphore(1 if (folder / "supplement.json").exists() else 4)

    async def task(i, m, client):
        db, window = get_case(i)
        async with semaphore:
            result = await decide(Reuse(original, client), db, window, m, "tagged-v3")
        return dict(case=cases[i], method=m, **result)

    keys = [(i, m) for i in range(len(cases)) for m in METHODS]
    path = folder / "predictions.json"
    if live and not path.exists():
        gateway = Gateway(folder, MODEL, Quota(limit, folder.glob("requests.jsonl")))
        gateway.rejected.update(blocked)
        try:
            results = await asyncio.gather(
                *(task(i, m, gateway) for i, m in keys), return_exceptions=True
            )
            errors = [
                (cases[i], m, type(r).__name__, str(r)[:160])
                for (i, m), r in zip(keys, results, strict=True)
                if isinstance(r, BaseException)
            ]
            if errors:
                print("Unresolved", errors, flush=True)
                raise ValueError("incomplete predictions; no labels opened")
            sync(path, results)
        finally:
            await gateway.http.aclose()
    replay = Replay(folder, MODEL)
    frozen = read(path)
    assert len(frozen) == len(keys)
    assert all(
        [await task(i, m, replay) == r for (i, m), r in zip(keys, frozen, strict=True)]
    )
    sync(
        folder / "verified.json",
        dict(
            code=code_hash(),
            count=len(keys),
            predictions=file_hash(path),
            responses=file_hash(folder / "responses.jsonl"),
            requests=file_hash(folder / "requests.jsonl"),
            config=file_hash(folder / "plan.json"),
            **(
                {
                    "supplements": {
                        p.name: file_hash(p)
                        for p in sorted(folder.glob("supplement*.json"))
                    }
                }
                if (folder / "supplement.json").exists()
                else {}
            ),
        ),
    )
    # Reference join begins here, after all case/method outputs are immutable and verified.
    if independent:
        path = native.FOLDER / "sealed/labels.csv"
        assert file_hash(path) == read(native.FOLDER / "manifest.json")["labels_sha256"]
        with path.open(newline="") as f:
            reference = {
                x["case"]: (int(x["gold"]), x["author"] or None)
                for x in csv.DictReader(f)
            }
        assert set(reference) == set(cases)
    else:
        reference = {str(i): (int(row[1]), row[2]) for i, row in enumerate(hand.CASES)}
    rows = []
    for i, case in enumerate(cases):
        gold, author = reference[case]
        day = get_case(i)[1][-1]
        methods = {v["method"]: v for v in frozen if v["case"] == case}
        rows.append(
            dict(
                org=case,
                user=day["user"],
                day=day["day"],
                methods=methods,
                gold=gold,
                author=author,
            )
        )
    scores = pipeline_counts(rows)
    scores["rows"] = [
        dict(
            case=r["org"],
            gold=r["gold"],
            author=r["author"],
            scores={m: v["score"] for m, v in r["methods"].items()},
            nominated=[u["employee"] for u in r["methods"]["morpheus"]["candidates"]],
        )
        for r in rows
    ]
    sync(folder / "metrics.json", scores)
    print(kind, "replayed", len(keys), scores["methods"])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("kind", choices=["hand", "native"])
    p.add_argument("--live", action="store_true")
    p.add_argument(
        "--extra-tokens",
        type=int,
        default=0,
        help="Cumulative cap increase for an interrupted run",
    )
    args = p.parse_args()
    asyncio.run(run(args.kind, args.live, args.extra_tokens))
