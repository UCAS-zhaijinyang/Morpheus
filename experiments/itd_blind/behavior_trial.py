"""Paired behavior-v6 development trial. The default command only verifies existing results."""

import argparse
import asyncio
from contextlib import ExitStack
import fcntl
import json
import os
from pathlib import Path

from . import run
from .acceptance import read, require, trace_checks
from .archive_review import MODEL, _settings
from .archived_context import BASE as V4, PILOT, replay_context
from .archived_peer import BASE as V5, CODE as V5_CODE
from .audit import FORBIDDEN
from .dataset import DATASET, OUT
from .gateway import Gateway, Quota
from .joint_report import summarize
from .peer_fixtures import CASE_IDS, FOLDER
from .peer_report import paired_decisions, references
from .peer_trial import inputs
from .pipeline import pipeline_counts
from .public import METHODS, ORGS, SECRET, compact, digest, file_hash
from .smoke_report import billing, load_rows
from .validate_tagged import allowance, sync

PROTOCOL = "behavior-v6"
BASE = OUT / PROTOCOL
ROOT = BASE / "trial"
LIMIT = 210_000
CAPTURES = ("plan.json", "requests.jsonl", "responses.jsonl", "predictions.json")


# The allowance update changes the runner only. Preserve the original signed
# input plan and keep a separate digest of this runner and the consumed log.
INITIAL_PLAN = "a4a3be796a00b5e91c702aba897ac7fb1197bee2aaa64459e57ba88e74b0dbc6"
INITIAL_RUNNER = "f632b567b4ba158123fd29257ca2fdbdc2dcf61d8ec63e24207c3cda45565b26"


def planned_runner():
    path = ROOT / "plan.json"
    if path.is_file() and file_hash(path) == INITIAL_PLAN:
        old = (
            BASE
            / "source"
            / run.code_hash()
            / "Morpheus-Harness/experiments/itd_blind/behavior_trial.py"
        )
        require(file_hash(old) == INITIAL_RUNNER, "missing original trial source")
        return INITIAL_RUNNER
    return file_hash(Path(__file__))


def plan(items):
    from .behavior import BehaviorInvestigation

    require(run.PROTOCOL == PROTOCOL, "behavior-v6 must be the active detector")
    specs = {}
    for case, (db, window) in items.items():
        system, data = BehaviorInvestigation(db, window).messages()
        text = compact(data)
        require(
            not FORBIDDEN.search(text) and not SECRET.search(text), "unsafe preview"
        )
        specs[case] = dict(
            view=digest(window),
            source=digest(db.meta),
            first_input=digest([system, data]),
        )
    require(
        set(specs)
        == set(CASE_IDS) | {f"{org}/{day}" for org in ORGS for day in (0, 1)},
        "wrong development cohort",
    )
    return dict(
        protocol=PROTOCOL,
        code=run.code_hash(),
        trial=planned_runner(),
        fixture_manifest=file_hash(FOLDER / "manifest.json"),
        inputs=specs,
        model=MODEL,
        effort="low",
        temperature=0,
        threshold=0.50,
        token_cap=LIMIT,
        new_method="morpheus",
        baseline="peer-v5",
        mole="Detection only. Require exact offline replay of unchanged requests.",
        scope="Six historical days and eight stub-generated controls. No pooling.",
    )


def frozen(path, value, writing):
    if writing:
        sync(path, value)
    else:
        require(
            path.is_file() and read(path) == value, f"missing or changed {path.name}"
        )


async def capture(items, live, limit=LIMIT):
    """The only provider path. Stop on the first failure and preserve accepted turns."""

    async def one(client, case):
        db, window = items[case]
        result = await run.decide(client, db, window, "morpheus")
        return dict(case=case, method="morpheus", view=digest(window), **result)

    path = ROOT / "predictions.json"
    if live and not path.is_file():
        require(
            not (ROOT / "verified.json").exists()
            and not (BASE / "summary.json").exists(),
            "missing sealed predictions",
        )
        quota = Quota(limit, ROOT.glob("requests.jsonl"))
        client = Gateway(ROOT, MODEL, quota)
        try:
            records = [await one(client, case) for case in items]
        finally:
            await client.http.aclose()
        sync(path, records)
    records = read(path)
    replay = run.Replay(ROOT, MODEL)
    for case, saved in zip(items, records, strict=True):
        require(
            digest(saved) == digest(await one(replay, case)),
            f"changed decision: {case}",
        )
    trace = trace_checks(
        {(r["case"], items[r["case"]][1][-1]["day"], "morpheus"): r for r in records},
        load_rows(ROOT / "requests.jsonl"),
        load_rows(ROOT / "responses.jsonl"),
        MODEL,
    )
    cost = billing(ROOT)
    require(
        cost["tokens"] + cost["estimated_reserve"] <= limit, "trial allowance exceeded"
    )
    verified = dict(
        count=len(records),
        code=run.code_hash(),
        trace=trace,
        runner_sha256=file_hash(Path(__file__)),
        supplements={
            p.name: file_hash(p) for p in sorted(ROOT.glob("supplement*.json"))
        },
        hashes={name: file_hash(ROOT / name) for name in CAPTURES},
    )
    frozen(ROOT / "verified.json", verified, live)
    return records, verified, cost


async def compare(items, records, archived):
    """Require the v6 MOLE requests, tool turns and returned decisions to match the archive."""
    old = await paired_decisions(items, archived)
    clients = {org: run.Replay(PILOT / org, MODEL) for org in ORGS}
    native = run.Replay(V4 / "native", MODEL)
    pairs = {}
    for (case, (db, window)), record in zip(items.items(), records, strict=True):
        prior = old[case][1]
        require(
            record["case"] == case and record["view"] == prior["morpheus"]["view"],
            "mismatched focal day",
        )
        client = native if case in CASE_IDS else clients[db.org]
        for method in ("sequential", "rlm"):
            fresh = await run.decide(client, db, window, method)
            identity = (
                dict(case=case)
                if case in CASE_IDS
                else dict(org=db.org, user=window[-1]["user"], day=window[-1]["day"])
            )
            expected = dict(**identity, method=method, view=digest(window), **fresh)
            require(
                digest(expected) == digest(prior[method]),
                f"changed MOLE: {case}/{method}",
            )
        pairs[case] = (prior, dict(prior, morpheus=record))
    return pairs


def cohort_summary(cases, items, pairs, refs):
    def scored(index):
        days, rows = [], []
        for case in cases:
            day, methods, ref = items[case][1][-1], pairs[case][index], refs[case]
            days.append(
                dict(org=case, user=day["user"], day=day["day"], methods=methods, **ref)
            )
            rows.append(
                dict(
                    case=case,
                    gold=ref["gold"],
                    author=ref["author"],
                    scores={m: methods[m]["score"] for m in METHODS},
                    nominated=[
                        c["employee"] for c in methods["morpheus"]["candidates"]
                    ],
                )
            )
        return summarize(pipeline_counts(days), rows)

    before, current = scored(0), scored(1)
    for old, row in zip(before["rows"], current["rows"], strict=True):
        record = pairs[row["case"]][1]["morpheus"]
        row.update(
            previous_morpheus_score=old["scores"]["morpheus"],
            previous_morpheus_nominated=old["nominated"],
            behavior=record["review"]["behavior"],
            source_checks=record["source_checks"],
            turns=len(record["queries"]),
        )
    current["previous_morpheus"] = before["methods"]["morpheus"]
    return current


def execute(live=False, prepare=False, extra=0):
    require(DATASET == "activity-actions-v3", "wrong trial dataset")
    require(not (live and prepare), "choose one mode")
    require(
        type(extra) is int and extra >= 0 and (live or not extra),
        "supplement requires a live resume",
    )
    with _settings(), ExitStack() as stack:
        if live or prepare:
            ROOT.mkdir(parents=True, exist_ok=True)
            lock = stack.enter_context((ROOT / "lock").open("a"))
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(
            not (ROOT / "reuse.json").exists(),
            "do not import unrelated captures",
        )
        items = inputs(stack)
        spec = plan(items)
        plan_file = ROOT / "plan.json"
        if not plan_file.exists():
            require(
                not any((ROOT / p).exists() for p in CAPTURES[1:]), "unbound captures"
            )
        frozen(plan_file, spec, live or prepare)
        if prepare:
            return spec
        limit = allowance(ROOT, LIMIT, extra, live)
        if limit != LIMIT:
            frozen(
                ROOT / "continuation.json",
                dict(
                    initial_plan=file_hash(plan_file),
                    runner_sha256=file_hash(Path(__file__)),
                    code=spec["code"],
                ),
                live,
            )
        records, verified, cost = asyncio.run(capture(items, live, limit))
        require(
            spec == plan(items) and verified["count"] == len(items) == 14,
            "incomplete trial or changed protocol",
        )
        # No archived model responses, references or prior scores until the new
        # predictions have been frozen and replayed, including every retry.
        archived = replay_context()
        pairs = asyncio.run(compare(items, records, archived))
        refs = references(items)
        historical = [c for c in items if c not in CASE_IDS]
        require(len(pairs) == 14 and len(historical) == 6, "incomplete comparison")
        report = dict(
            protocol=PROTOCOL,
            code=spec["code"],
            model=MODEL,
            effort="low",
            temperature=0,
            threshold=0.50,
            scope=spec["scope"],
            attribution="Morpheus only. All known-source positives remain in the denominator.",
            previous_protocol="peer-v5",
            previous_code=V5_CODE,
            previous_summary_sha256=file_hash(V5 / "summary.json"),
            verified=verified,
            billing=cost,
            initial_token_cap=LIMIT,
            token_cap=limit,
            offline_mole_decisions=2 * len(pairs),
            report_provider_calls=0,
            historical=cohort_summary(historical, items, pairs, refs),
            native=cohort_summary(CASE_IDS, items, pairs, refs),
        )
        frozen(BASE / "summary.json", report, live)
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--prepare", action="store_true", help="Freeze only the public input plan"
    )
    mode.add_argument(
        "--live",
        action="store_true",
        help=f"Fill missing Morpheus turns sequentially, cap {LIMIT}",
    )
    parser.add_argument(
        "--extra",
        type=int,
        default=0,
        help="explicit cumulative supplement on an interrupted live trial",
    )
    args = parser.parse_args()
    if args.prepare or args.live:
        os.umask(0o077)
    result = execute(live=args.live, prepare=args.prepare, extra=args.extra)
    if args.prepare:
        print(
            PROTOCOL,
            result["code"],
            len(result["inputs"]),
            "planned",
            ROOT / "plan.json",
        )
    else:
        print(
            json.dumps(
                {k: result[k]["methods"] for k in ("historical", "native")}, indent=2
            )
        )
        print(result["billing"]["tokens"], "tokens", BASE / "summary.json")


if __name__ == "__main__":
    main()
