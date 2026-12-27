"""Metered, label-free model turns shared by isolated utility evaluations."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import contextlib
from io import StringIO
import json
import os
from pathlib import Path
import re
import sqlite3
from unittest.mock import patch

from morpheus.enterprise.audit import encode
from morpheus.enterprise.batch import publish
from morpheus.enterprise.checkpoint import Tape, fingerprint
from morpheus.model import tinyagent
from scripts import generate_calendar_batch as billing

MODEL = "gpt-6-luna"


def require(value, reason):
    if not value:
        raise ValueError(reason)


def offline(*args, **kwargs):
    raise RuntimeError("Model calls disabled during replay")


def one(folder, ident, execute, live, limit):
    """Never query the provider on a partial or mismatched replay."""
    require(re.fullmatch(r"[a-z0-9_-]+", ident), "Invalid task key")
    path = folder / f"{ident}.json"

    def run(prior):
        stream = StringIO()
        tape = Tape.activity(stream, prior, token_budget=250_000)
        tape.begin(ident, tinyagent.DeepSeekModel(MODEL, max_tokens=limit))
        result = execute(ident, tape)
        tape.finish()
        return {"result": result, "decision": json.loads(stream.getvalue())}

    if not path.exists():
        if not live:
            raise FileNotFoundError(path)
        publish(path, run(None))
    record = billing.read(path)
    prior = record["decision"]
    require(prior and prior.get("calls"), "No decisions to replay")
    # Some local services use tuples (e.g. directory partners). Compare the
    # complete serialized record, including order, keys, numbers and evidence.
    require(encode(run(prior)) == encode(record), f"Replay drift in {ident}")
    return record


def campaign(root: Path, name, tasks, execute, *, live, limit, cap, workers=5):
    os.umask(0o077)
    require(tasks and len(set(tasks)) == len(tasks), "Invalid task set")
    folder = root / "decisions"
    plan = dict(
        protocol=name,
        model=MODEL,
        temperature=0,
        effort="low",
        limit=limit,
        tasks=len(tasks),
        inputs=fingerprint(tasks),
    )
    if live:
        folder.mkdir(parents=True, exist_ok=True)
        if not (root / "plan.json").exists():
            publish(root / "plan.json", plan)
        if not (root / "budget.json").exists():
            publish(root / "budget.json", {"usd": cap})
        billing.init(root, (name,))
    require(billing.read(root / "plan.json") == plan, "Changed input or protocol")
    require((root / "meter.sqlite").is_file(), "Missing meter")
    require(
        not {p.stem for p in folder.glob("*.json")} - set(tasks), "Unplanned decisions"
    )
    send = offline
    if live:
        backend, rates, _ = billing.profile(MODEL)
        with patch.object(billing, "profile", return_value=(backend, rates, (name,))):
            send = billing.metered(root, name, tinyagent.urlopen, MODEL)

    def job(key):
        return one(folder, key, execute, live, limit)

    with patch.object(tinyagent, "urlopen", send):
        keys = list(tasks)
        # An unavailable route must fail before the parallel phase.
        records = [job(keys[0])]
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(job, k) for k in keys[1:]]
            try:
                for fut in futures:
                    records.append(fut.result())
                    if len(records) % 25 == 0:
                        print(name, len(records), "/", len(keys), flush=True)
            finally:
                for fut in futures:
                    fut.cancel()
    with contextlib.closing(billing.connect(root)) as db:
        db.row_factory = sqlite3.Row
        usage = dict(
            db.execute("SELECT * FROM totals WHERE company=?", (name,)).fetchone()
        )
        actual = Counter(
            tuple(r)
            for r in db.execute(
                "SELECT request_hash,input+output FROM calls WHERE company=? AND http=200 AND error IS NULL",
                (name,),
            )
        )
    expected = Counter(
        (r["key"], r["tokens"]) for doc in records for r in doc["decision"]["calls"]
    )
    require(not usage["inflight"] and not (expected - actual), "Incomplete metering")
    return {k: v["result"] for k, v in zip(keys, records, strict=True)}, dict(
        plan=plan,
        usage=usage,
        replayed=len(records),
        extra_metered_responses=sum((actual - expected).values()),
        decisions=fingerprint(records),
    )
