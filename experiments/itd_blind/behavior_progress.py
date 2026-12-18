"""Verify complete and interrupted public trial turns offline, without opening outcomes."""

import asyncio
from collections import Counter
from contextlib import ExitStack
import fcntl
import json
import os

from . import behavior_trial as trial, run
from .acceptance import check_audit, read, require, trace_checks
from .public import ORGS, ROOT, digest, file_hash, write
from .smoke_report import billing, load_rows


class MissingTurn(Exception):
    pass


def verify_progress_inputs(items, audit_path):
    """Verify the old capture after a storage-only change, without re-signing it."""
    plan_path = trial.ROOT / "plan.json"
    saved = read(plan_path)
    if saved["code"] == run.code_hash():
        require(trial.plan(items) == saved, "changed trial")
        check_audit(read(audit_path), {o: items[o + "/0"][0] for o in ORGS})
        return saved["code"]

    # This exception belongs exclusively to offline inspection of this pinned
    # capture. Live execution and acceptance still require the current hashes.
    require(file_hash(plan_path) == trial.INITIAL_PLAN, "unrecognized archived trial")
    source = trial.BASE / "source" / saved["code"]
    archived = {}
    for path in run.protocol_files():
        archived[path.name] = file_hash(source / path.relative_to(ROOT))
        expected = archived[path.name]
        if path.name == "dataset.py":
            # Exact reader revision that routes v3 SQLite access to its backup.
            expected = (
                "074241399ac15d279ccf3bd5726a613c8fe32cd26cc3fca940276e88a5131bd8"
            )
        require(file_hash(path) == expected, f"unrecognized change to {path.name}")
    require(digest(archived) == saved["code"], "changed archived protocol")
    require(
        file_hash(source / "Morpheus-Harness/experiments/itd_blind/behavior_trial.py")
        == trial.INITIAL_RUNNER
        and file_hash(trial.FOLDER / "manifest.json") == saved["fixture_manifest"]
        and file_hash(audit_path)
        == "c13652e9f3150f23af0512844396c12f20bc11401325e5df2633480640245620",
        "archived trial source, fixtures or audit changed",
    )
    require(set(items) == set(saved["inputs"]), "changed development cohort")
    for case, (db, window) in items.items():
        system, data = run.BehaviorInvestigation(db, window).messages()
        require(
            saved["inputs"][case]
            == dict(
                view=digest(window),
                source=digest(db.meta),
                first_input=digest([system, data]),
            ),
            "changed archived trial input",
        )
    return saved["code"]


class Inventory(run.Replay):
    def __init__(self, folder, model):
        super().__init__(folder, model)
        self.used = set()

    async def request(self, phase, system, data, valid, audit):
        key = run.cache_key(self.model, phase, system, data)
        if key not in self.saved:
            raise MissingTurn(phase)
        self.used.add(key)
        return await super().request(phase, system, data, valid, audit)


async def check_items(items, folder, model):
    client = Inventory(folder, model)
    finished, missing = {}, {}
    requests = load_rows(folder / "requests.jsonl")
    replies = load_rows(folder / "responses.jsonl")
    for case, (db, w) in items.items():
        try:
            decision = await run.decide(client, db, w, "morpheus")
        except MissingTurn as stop:
            missing[case] = str(stop)
            continue
        finished[case, w[-1]["day"], "morpheus"] = decision
    keys = {key for r in finished.values() for _, key in r["queries"]}
    require(client.used == set(client.saved), "unmatched trial turn")
    require(len(replies) == len(client.saved), "duplicate trial turn")
    stats = trace_checks(
        finished,
        [r for r in requests if r["hash"] in keys],
        [r for r in replies if r["hash"] in keys],
        model,
    )
    return dict(
        planned=len(items),
        completed=len(finished),
        missing=missing,
        verified_turns=stats["accepted"],
        partial_turns=len(client.used - keys),
        public_edit_assessments=sum(
            len(r["review"]["behavior"]["assessments"]) for r in finished.values()
        ),
    )


def build():
    with ExitStack() as stack:
        lock = stack.enter_context((trial.ROOT / "lock").open("r"))
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        items = trial.inputs(stack)
        audit = trial.OUT / "behavior_v6_check.json"
        capture_code = verify_progress_inputs(items, audit)
        counts = asyncio.run(check_items(items, trial.ROOT, trial.MODEL))
        expenses = billing(trial.ROOT)
        links = read(trial.BASE / "ambiguity.json")
        coverage = read(trial.BASE / "coverage.json")
        require(
            coverage["code"] == capture_code
            and coverage["ambiguity_sha256"]
            == file_hash(trial.BASE / "ambiguity.json"),
            "incompatible coverage",
        )
        group_counts = {}
        for group, metric in (("all_groups", "groups"), ("applied", "applied")):
            sums = Counter()
            for org in ORGS:
                row = coverage["scenarios"][org]
                require(
                    row["public_sha256"]
                    == links["scenarios"][org]["public_sha256"]
                    == items[org + "/0"][0].meta["database"],
                    "changed database",
                )
                sums.update(row[group])
            require(sums["groups"] == links["overall"][metric], "unmatched aggregation")
            group_counts[group] = dict(sums)
        return dict(
            protocol=trial.PROTOCOL,
            code=capture_code,
            verifier_code=run.code_hash(),
            provider_calls=0,
            scope="Input coverage and replay progress only. No performance estimates or labels.",
            progress=counts,
            billing=expenses,
            public_coverage=group_counts,
            hashes={
                str(path.relative_to(trial.OUT)): file_hash(path)
                for path in [
                    audit,
                    trial.BASE / "coverage.json",
                    trial.BASE / "ambiguity.json",
                    *(
                        trial.ROOT / p
                        for p in ("plan.json", "requests.jsonl", "responses.jsonl")
                    ),
                ]
            },
        )


def main():
    os.umask(0o077)
    progress = build()
    write(trial.BASE / "progress.json", progress)
    print(json.dumps(progress, indent=2))


if __name__ == "__main__":
    main()
