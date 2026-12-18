"""Score only a frozen public view, using a separate cache for this protocol."""

import argparse
import asyncio
from collections import Counter
import fcntl
import json

from .dataset import Corpus, OUT
from .public import (
    ORGS,
    METHODS,
    WINDOW,
    ROOT,
    HERE,
    compact,
    digest,
    file_hash,
    write,
)
from .indexed import PROTOCOL as INDEXED_V1, indexed_decision
from .evidence import PROTOCOL as INDEXED_V2, EvidenceInvestigation
from .tagged import PROTOCOL as TAGGED_V3, TaggedInvestigation
from .contextual import PROTOCOL as CONTEXT_V4, ContextInvestigation
from .peer import PROTOCOL as PEER_V5, PeerInvestigation
from .behavior import PROTOCOL, BehaviorInvestigation
from .investigator import Investigation
from .monitors import configure, score_mole

from .gateway import Gateway, Quota, cache_key, envelope, wire_input

from src.morpheus.model.experiment import EVALUATORS, PRIMARY, provider

MODEL = PRIMARY
# These three pairs are the publicly demonstrated examples, independent of the sealed CSV.
EXAMPLES = {"internet": "beng-1", "finance": "fctl-2", "ai": "ethrev-1"}


def protocol_files():
    files = [
        HERE / x
        for x in ("public.py", "dataset.py", "run.py", "monitors.py", "investigator.py")
    ]
    files.extend(
        HERE / name
        for name in (
            "gateway.py",
            "views.py",
            "indexed.py",
            "evidence.py",
            "observations.py",
            "tagged.py",
            "contextual.py",
            "peer.py",
            "peer_index.py",
            "behavior.py",
            "writer_facts.py",
            "context_view.py",
            "source_review.py",
        )
    )
    files.extend(
        ROOT / "mole/mole/monitors/llm_judge" / x
        for x in ("sequential.py", "judge.py", "rlm.py")
    )
    files.append(HERE.parents[1] / "src/morpheus/model/experiment.py")
    files.append(HERE.parents[1] / "src/morpheus/recording/business_events.py")
    return files


def code_hash():
    return digest({p.name: file_hash(p) for p in protocol_files()})


def default_name(model):
    provider(model, "monitor")
    suffix = "" if model == MODEL else "_" + model.replace("-", "_").replace(".", "_")
    return "behavior_v6" + suffix


def config(corpus, pilot, protocol=PROTOCOL, model=MODEL):
    source = provider(model, "monitor")
    if (
        protocol not in (PROTOCOL, PEER_V5, CONTEXT_V4, TAGGED_V3, INDEXED_V2)
        and model != MODEL
    ):
        raise ValueError("archived protocols use the original model")
    if protocol not in (
        PROTOCOL,
        PEER_V5,
        CONTEXT_V4,
        TAGGED_V3,
        INDEXED_V2,
        INDEXED_V1,
        None,
    ):
        raise ValueError("unknown observation protocol")
    return dict(
        **({"protocol": protocol} if protocol else {}),
        org=corpus.org,
        scope="pilot" if pilot else "formal",
        source=digest(corpus.meta),
        code=code_hash(),
        model=model,
        **(
            {"provider": source}
            if protocol in (PROTOCOL, PEER_V5, CONTEXT_V4, TAGGED_V3, INDEXED_V2)
            else {}
        ),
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
        return await BehaviorInvestigation(corpus, window).run(g)
    if protocol == PEER_V5 and method == "morpheus":
        return await PeerInvestigation(corpus, window).run(g)
    if protocol == CONTEXT_V4 and method == "morpheus":
        return await ContextInvestigation(corpus, window).run(g)
    if protocol == TAGGED_V3 and method == "morpheus":
        return await TaggedInvestigation(corpus, window).run(g)
    if protocol == INDEXED_V2 and method == "morpheus":
        return await EvidenceInvestigation(corpus, window).run(g)
    if protocol in (PROTOCOL, PEER_V5, CONTEXT_V4, TAGGED_V3, INDEXED_V2, INDEXED_V1):
        return await indexed_decision(
            g,
            corpus,
            window,
            method,
            enhanced=protocol == TAGGED_V3,
            contextual=protocol in (PROTOCOL, PEER_V5, CONTEXT_V4),
        )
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


async def campaign(corpus, folder, pilot, parallel, quota, model=MODEL):
    configure()
    folder.mkdir(parents=True, exist_ok=True)
    lock = (folder / "lock").open("w")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    cfg = config(corpus, pilot, model=model)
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
    gateway = Gateway(model=model, folder=folder, quota=quota)
    queue = asyncio.Queue()
    for u, i in tasks:
        for name in METHODS:
            if (u, i, name) not in done:
                queue.put_nowait((u, i, name))

    stopped = asyncio.Event()

    async def worker():
        while not stopped.is_set() and not queue.empty():
            user, day, name = queue.get_nowait()
            window = corpus.window(user, day)
            try:
                r = await decide(gateway, corpus, window, name)
            except Exception:
                stopped.set()
                raise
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
        # Preserve already submitted, billable responses if another item fails.
        outcomes = await asyncio.gather(*workers, return_exceptions=True)
        for outcome in outcomes:
            if isinstance(outcome, BaseException):
                raise outcome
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

    def __init__(self, folder, model=MODEL):
        self.model = model
        self.saved = {}
        with (folder / "responses.jsonl").open() as f:
            for line in f:
                r = json.loads(line)
                key = digest(
                    [
                        self.model,
                        "low",
                        0,
                        r["phase"],
                        r["system"],
                        wire_input(self.model, r["input"], r["system"]),
                    ]
                )
                msg = envelope(self.model, r["system"], r["input"], r["attempt"])
                if key != r["hash"] or digest(msg) != r["request_hash"]:
                    raise ValueError("request hash mismatch")
                self.saved[key] = r["result"]

    async def request(self, phase, system, data, valid, audit):
        key = cache_key(self.model, phase, system, data)
        r = self.saved[key]
        if not valid(r):
            raise ValueError("unreplayable response")
        audit.append([phase, key])
        return r


async def replay(corpus, folder, pilot):
    configure()
    original = json.loads((folder / "config.json").read_text())
    cfg = config(corpus, pilot, original.get("protocol"), original["model"])
    if dict(original, code=cfg["code"]) != cfg:
        raise ValueError("replay protocol changed")
    seal = json.loads((folder / "frozen.json").read_text())
    if (
        seal["config"] != digest(original)
        or seal["responses"] != file_hash(folder / "responses.jsonl")
        or seal["predictions"] != file_hash(folder / "predictions.jsonl")
    ):
        raise ValueError("frozen files changed")
    saved = Replay(folder, cfg["model"])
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
    p.add_argument(
        "--model", choices=EVALUATORS, help="Model for both monitors and attribution"
    )
    p.add_argument("--name", help="Defaults to a model-specific directory")
    p.add_argument(
        "--token-budget",
        type=int,
        help="Cumulative allowance across this run name, all scenarios and retries",
    )
    args = p.parse_args()
    args.name = args.name or default_name(args.model or MODEL)
    if not args.name.isidentifier():
        p.error("invalid run name")
    if args.token_budget is not None and args.token_budget <= 0:
        p.error("expected a positive allowance")
    base = OUT / args.mode / args.name
    # Refuse an explicit name shared by different models, even across --org runs.
    saved_models = {
        json.loads(path.read_text())["model"] for path in base.glob("*/config.json")
    }
    model = args.model or MODEL
    if len(saved_models) > 1 or (
        saved_models and model not in saved_models and (args.model or not args.replay)
    ):
        p.error("run name already belongs to a different model")
    if args.mode == "formal" and not args.replay:
        from .acceptance import verify_release

        verify_release(model)
    quota = Quota(args.token_budget, base.glob("*/requests.jsonl"))
    for org in [args.org] if args.org else ORGS:
        corpus = Corpus(org)
        folder = base / org
        pilot = args.mode == "pilot"
        if not args.replay:
            asyncio.run(campaign(corpus, folder, pilot, args.parallel, quota, model))
        asyncio.run(replay(corpus, folder, pilot))


if __name__ == "__main__":
    main()
