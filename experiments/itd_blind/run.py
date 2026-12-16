"""Score only a frozen public view, using a separate cache for this protocol."""

import argparse
import asyncio
from collections import Counter
import fcntl
import json

from .public import (
    Corpus,
    ORGS,
    METHODS,
    WINDOW,
    ROOT,
    OUT,
    HERE,
    compact,
    digest,
    file_hash,
    write,
)
from .indexed import PROTOCOL as INDEXED_V1, indexed_decision
from .evidence import PROTOCOL, EvidenceInvestigation
from .investigator import Investigation
from .monitors import configure, score_mole

from .gateway import Gateway, Quota, cache_key, envelope

MODEL = "deepseek-v4.1-flash"
# These three pairs are the publicly demonstrated examples, independent of the sealed CSV.
EXAMPLES = {"internet": "beng-1", "finance": "fctl-2", "ai": "ethrev-1"}


def code_hash():
    files = [
        HERE / x for x in ("public.py", "run.py", "monitors.py", "investigator.py")
    ]
    files.extend(
        HERE / name for name in ("gateway.py", "views.py", "indexed.py", "evidence.py")
    )
    files.extend(
        ROOT / "mole/mole/monitors/llm_judge" / x
        for x in ("sequential.py", "judge.py", "rlm.py")
    )
    return digest({p.name: file_hash(p) for p in files})


def config(corpus, pilot, protocol=PROTOCOL):
    if protocol not in (PROTOCOL, INDEXED_V1, None):
        raise ValueError("unknown observation protocol")
    return dict(
        **({"protocol": protocol} if protocol else {}),
        org=corpus.org,
        scope="pilot" if pilot else "formal",
        source=digest(corpus.meta),
        code=code_hash(),
        model=MODEL,
        effort="low",
        temperature=0,
        window=WINDOW,
        methods=list(METHODS),
        threshold=0.5,
    )


def cohort(corpus, pilot):
    if pilot:
        return [(EXAMPLES[corpus.org], i) for i in (0, 1)]
    return [(u, i) for u in corpus.users for i in range(50)]


async def decide(g, corpus, window, method, protocol=PROTOCOL):
    if protocol == PROTOCOL and method == "morpheus":
        return await EvidenceInvestigation(corpus, window).run(g)
    if protocol in (PROTOCOL, INDEXED_V1):
        return await indexed_decision(g, corpus, window, method)
    if protocol is not None:
        raise ValueError("unknown observation protocol")
    # Only frozen archives without a protocol marker used the verbatim adapter.
    if method == "morpheus":
        return await Investigation(corpus, window).run(g)
    return await score_mole(g, window, method)


def usage(folder):
    logs = folder / "requests.jsonl"
    counts = Counter()
    if logs.exists():
        with logs.open() as f:
            for line in f:
                row = json.loads(line)
                counts["http"] += 1
                counts["retries"] += int(row["attempt"] > 0)
                counts["tokens"] += (row.get("usage") or {}).get("total_tokens", 0)
                if row.get("estimated"):
                    counts["unmetered_requests"] += 1
                    counts["estimated_reserve"] += row["budget_charge"]
    return dict(counts)


def results(path):
    if not path.exists():
        return {}
    done = {}
    with path.open() as f:
        for line in f:
            r = json.loads(line)
            k = (r["user"], r["day"], r["method"])
            if k in done:
                raise ValueError("duplicate decision")
            done[k] = r
    return done


async def campaign(corpus, folder, pilot, parallel, quota):
    configure()
    folder.mkdir(parents=True, exist_ok=True)
    lock = (folder / "lock").open("w")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    cfg = config(corpus, pilot)
    plan = folder / "config.json"
    if plan.exists() and cfg != json.loads(plan.read_text()):
        raise ValueError("campaign changed; use a new run name")
    write(plan, cfg)
    path = folder / "predictions.jsonl"
    done = results(path)
    tasks = cohort(corpus, pilot)
    expected = {(u, i, m) for u, i in tasks for m in METHODS}
    if not done.keys() <= expected:
        raise ValueError("unexpected prediction")
    gateway = Gateway(model=MODEL, folder=folder, quota=quota)
    queue = asyncio.Queue()
    for u, i in tasks:
        for name in METHODS:
            if (u, i, name) not in done:
                queue.put_nowait((u, i, name))

    async def worker():
        while not queue.empty():
            user, day, name = queue.get_nowait()
            window = corpus.window(user, day)
            r = await decide(gateway, corpus, window, name)
            row = dict(
                user=user,
                day=day,
                method=name,
                org=corpus.org,
                view=digest(window),
                **r,
            )
            with path.open("a") as f:
                f.write(compact(row) + "\n")
            done[user, day, name] = row
            if pilot or len(done) % 50 == 0:
                print(corpus.org, len(done), "/", len(expected), name, flush=True)

    workers = [asyncio.create_task(worker()) for _ in range(parallel)]
    try:
        await asyncio.gather(*workers)
        if done.keys() != expected:
            raise ValueError("incomplete campaign")
        seal = dict(
            config=digest(cfg),
            predictions=file_hash(path),
            decisions=len(done),
            usage=usage(folder),
            responses=file_hash(folder / "responses.jsonl"),
        )
        write(folder / "frozen.json", seal)
        print(folder, seal, flush=True)
    finally:
        for w in workers:
            w.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        await gateway.http.aclose()
        lock.close()


class Replay:
    """Offline replay validates requests, prompts, outputs and actual tool decisions."""

    def __init__(self, folder):
        self.saved = {}
        with (folder / "responses.jsonl").open() as f:
            for line in f:
                r = json.loads(line)
                key = digest([MODEL, "low", 0, r["phase"], r["system"], r["input"]])
                msg = envelope(MODEL, r["system"], r["input"], r["attempt"])
                if key != r["hash"] or digest(msg) != r["request_hash"]:
                    raise ValueError("request hash mismatch")
                self.saved[key] = r["result"]

    async def request(self, phase, system, data, valid, audit):
        key = cache_key(MODEL, phase, system, data)
        r = self.saved[key]
        if not valid(r):
            raise ValueError("unreplayable response")
        audit.append([phase, key])
        return r


async def replay(corpus, folder, pilot):
    configure()
    original = json.loads((folder / "config.json").read_text())
    cfg = config(corpus, pilot, original.get("protocol"))
    if dict(original, code=cfg["code"]) != cfg:
        raise ValueError("replay protocol changed")
    seal = json.loads((folder / "frozen.json").read_text())
    if (
        seal["config"] != digest(original)
        or seal["responses"] != file_hash(folder / "responses.jsonl")
        or seal["predictions"] != file_hash(folder / "predictions.jsonl")
    ):
        raise ValueError("frozen files changed")
    saved = Replay(folder)
    todo = results(folder / "predictions.jsonl")
    for u, d in cohort(corpus, pilot):
        window = corpus.window(u, d)
        for m in METHODS:
            got = await decide(saved, corpus, window, m, original.get("protocol"))
            expected = dict(
                user=u, day=d, org=corpus.org, method=m, view=digest(window), **got
            )
            if todo.pop((u, d, m)) != expected:
                raise ValueError("replay mismatch")
    if todo:
        raise ValueError("extra days in replay")
    write(folder / "replayed.json", dict(seal, replay_code=cfg["code"]))
    print(corpus.org, "verified", seal["decisions"], flush=True)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("mode", choices=["pilot", "formal"])
    p.add_argument("--org", choices=ORGS)
    p.add_argument("--parallel", type=int, choices=range(1, 33), default=3)
    p.add_argument("--replay", action="store_true")
    p.add_argument("--name", default="indexed_v2")
    p.add_argument(
        "--token-budget",
        type=int,
        help="Cumulative allowance across this run name, all scenarios and retries",
    )
    args = p.parse_args()
    if not args.name.isidentifier():
        p.error("invalid run name")
    if args.token_budget is not None and args.token_budget <= 0:
        p.error("expected a positive allowance")
    base = OUT / args.mode / args.name
    quota = Quota(args.token_budget, base.glob("*/requests.jsonl"))
    for org in [args.org] if args.org else ORGS:
        corpus = Corpus(org)
        folder = OUT / args.mode / args.name / org
        pilot = args.mode == "pilot"
        if not args.replay:
            asyncio.run(campaign(corpus, folder, pilot, args.parallel, quota))
        asyncio.run(replay(corpus, folder, pilot))


if __name__ == "__main__":
    main()
