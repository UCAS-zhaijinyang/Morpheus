"""Read-only context-v4 replay for comparisons with newer harnesses.

Verify frozen evidence, then re-create every decision with the explicit v4
adapter. No scoring, new captures, archived code execution or model requests.
"""

import asyncio
import json

from .acceptance import read, require
from .archive_review import MODEL, _client, _settings
from .context_trial import BASE, CASES, VARIANTS, observations
from .dataset import Corpus, DATASET, OUT
from .native_fixtures import CASE_IDS
from .public import METHODS, ORGS, digest, file_hash
from .run import cohort, decide, results

PROTOCOL = "context-v4"
CODE = "ecc0041235f51a60566b183ebfa347aaa7f8817f1d2fe079ac92fe1776c44fbd"
PILOT = OUT / "pilot/context_v4_minimax"
SOURCE = BASE / "source" / CODE
# Anchor the protocol, summary and all subordinate capture hashes outside the archive.
PINS = {
    BASE
    / "protocol.json": "8106c112894b828a72e7580d0572e3307a8db205a6e220fa92d6316610719f92",
    BASE
    / "summary.json": "c67f8337f193f09bd7eb50ece77b9e6956317097b9453005ad9a549ffd098ae7",
    SOURCE
    / "checksums.json": "6d08f65139c9f8f5cf5c7d9a67d7decc60c30261d62c53c5c111cb9573acd143",
    CASES
    / "manifest.json": "bddda7d925dd365c8a986688cb4169e6832c9837cfa5dc5be3ddccfd99daba93",
}
SETTINGS = dict(protocol=PROTOCOL, code=CODE, model=MODEL, effort="low", threshold=0.5)


def _verify(root, hashes):
    for name, expected in hashes.items():
        require(file_hash(root / name) == expected, f"changed v4 artifact: {name}")


def _check_archive():
    require(DATASET == "activity-actions-v3", "wrong v4 dataset")
    for path, expected in PINS.items():
        require(file_hash(path) == expected, f"changed v4 seal: {path.name}")
    _verify(SOURCE, read(SOURCE / "checksums.json"))
    spec, report = read(BASE / "protocol.json"), read(BASE / "summary.json")
    require(
        SETTINGS.items() <= spec.items()
        and SETTINGS.items() <= report.items()
        and digest(spec["sources"]) == CODE
        and report["replayed_decisions"] == 54,
        "wrong context-v4 protocol",
    )
    audit_file = OUT / "context_v4_check.json"
    require(file_hash(audit_file) == report["audit"]["sha256"], "changed v4 audit")
    audit = read(audit_file)
    require(
        audit["protocol"] == PROTOCOL
        and audit["code"] == CODE
        and audit["provider_calls"] == 0,
        "wrong v4 public audit",
    )
    for org in ORGS:
        _verify(OUT, report["historical"]["replay"][org]["artifacts"])
    for group in ("native", "contrast"):
        root = BASE / group
        seal = report[group]["verified"]
        require(read(root / "verified.json") == seal, "changed v4 verification")
        _verify(root, seal["hashes"])
    return audit


async def _check_decision(client, db, window, method, original, **identity):
    fresh = await decide(client, db, window, method, protocol=PROTOCOL)
    record = dict(**identity, method=method, view=digest(window), **fresh)
    require(
        digest(record) == digest(original), f"v4 replay mismatch: {identity}/{method}"
    )
    return original


async def _historical(audit):
    output = {}
    for org in ORGS:
        root = PILOT / org
        cfg = read(root / "config.json")
        db = Corpus(org)
        try:
            require(
                SETTINGS.items() <= cfg.items()
                and cfg["scope"] == "pilot"
                and cfg["org"] == org
                and cfg["source"] == digest(db.meta)
                and audit["scenarios"][org]["public_hash"] == db.meta["database"],
                "changed v4 public inputs",
            )
            saved = results(root / "predictions.jsonl")
            client = _client(root)
            for user, day in cohort(db, True):
                window = db.window(user, day)
                for method in METHODS:
                    output[org, user, day, method] = await _check_decision(
                        client,
                        db,
                        window,
                        method,
                        saved.pop((user, day, method)),
                        org=org,
                        user=user,
                        day=day,
                    )
            require(not saved, "unexpected v4 historical prediction")
        finally:
            db.con.close()
    return output


async def _controls(group, cases):
    root = BASE / group
    plan = read(root / "plan.json")
    trial = SOURCE / "Morpheus-Harness/experiments/itd_blind/context_trial.py"
    require(
        SETTINGS.items() <= plan.items()
        and plan["group"] == group
        and plan["methods"] == list(METHODS)
        and plan["manifest"] == file_hash(CASES / "manifest.json")
        and plan["trial"] == file_hash(trial)
        and set(plan["inputs"]) == set(cases),
        "wrong v4 fixture plan",
    )
    records = read(root / "predictions.json")
    expected = [(case, method) for case in cases for method in METHODS]
    require(
        [(r["case"], r["method"]) for r in records] == expected,
        "incomplete or duplicate v4 fixture predictions",
    )
    client = _client(root)
    output = {}
    for (case, method), original in zip(expected, records, strict=True):
        db, window = observations(case, CASES)
        require(
            digest([db.edits, window]) == plan["inputs"][case], "changed v4 fixture"
        )
        output[case, method] = await _check_decision(
            client, db, window, method, original, case=case
        )
    return output


async def _replay(audit):
    return dict(
        historical=await _historical(audit),
        native=await _controls("native", CASE_IDS),
        contrast=await _controls("contrast", VARIANTS),
    )


def replay_context():
    """Return original predictions keyed by (org, user, day, method) or (case, method)."""
    audit = _check_archive()
    with _settings():
        groups = asyncio.run(_replay(audit))
    require(
        {k: len(v) for k, v in groups.items()}
        == dict(historical=18, native=24, contrast=12),
        "incomplete v4 archive",
    )
    return dict(count=54, provider_calls=0, **groups)


if __name__ == "__main__":
    result = replay_context()
    print(
        json.dumps(
            dict(verified=result["count"], provider_calls=result["provider_calls"])
        )
    )
