"""Read-only verification of peer-v5, independent of the active detector protocol.

The old source snapshot is evidence only. Execution uses the explicit v5
adapter and the recorded responses. No label file or provider is needed.
"""

import asyncio
from collections import Counter
from contextlib import ExitStack

from .acceptance import read, require
from .archive_review import MODEL, _client, _settings
from .dataset import DATASET, OUT
from .peer import PHASE, PROTOCOL, TOOLS
from .public import METHODS, ORGS, WINDOW, digest, file_hash
from .run import decide
from .smoke_report import billing, load_rows
from .validate_tagged import allowance

CODE = "73f00713f9e8c737b394b1c205738c947b94696cdb390e7e2b207e5fb48b7757"
BASE = OUT / "peer-v5"
ROOT = BASE / "trial"
SOURCE = BASE / "source" / CODE
SCRIPTS = SOURCE / "Morpheus-Harness/experiments/itd_blind"
LIMIT = 550000
# The original summary in turn pins all predictions, requests, responses,
# the plan (including its fixture manifest), the verification and both audits.
PINS = {
    SOURCE
    / "checksums.json": "d013a11cc6ea8414e723407cec245c381c5bfefac6001437d3d7033e4b939ee1",
    BASE
    / "summary.json": "5188b8a46f1bf7706b2cf0fae841d51f8f1ee15819a142a6df9499bdf7306bf4",
    BASE
    / "editor_ambiguity.json": "85a2c2d24a2e3c0b1dbc1a06265f75ffa4aade6b5b7a67580048c9fe0fa28d63",
    ROOT
    / "supplement.json": "fc0a36e2e0756a5c108199a0d99f4728283e4c727b5ca7e5d7d1b6f993cd7505",
}


def _check_hashes(hashes):
    for path, expected in hashes.items():
        require(
            path.is_file() and file_hash(path) == expected,
            f"changed v5 artifact: {path.name}",
        )


def check_archive():
    require(
        DATASET == "activity-actions-v3" and PROTOCOL == "peer-v5", "wrong v5 release"
    )
    _check_hashes(PINS)
    _check_hashes({SOURCE / k: v for k, v in read(SOURCE / "checksums.json").items()})
    report = read(BASE / "summary.json")
    seal = report["verified"]
    require(
        read(ROOT / "verified.json") == seal
        and seal["count"] == 14
        and report["code"] == seal["code"] == CODE
        and report["protocol"] == PROTOCOL
        and report["model"] == MODEL
        and report["threshold"] == 0.50,
        "wrong peer-v5 verification",
    )
    _check_hashes({ROOT / k: v for k, v in seal["hashes"].items()})
    _check_hashes(
        {
            BASE / "cases/manifest.json": read(ROOT / "plan.json")["fixture_manifest"],
            OUT / "peer_v5_check.json": report["audit"]["interface_sha256"],
            BASE / "public_links.json": report["audit"]["links_sha256"],
        }
    )
    limit = allowance(ROOT, LIMIT, 0, False)
    cost = billing(ROOT)
    require(
        report["initial_limit"] == LIMIT
        and report["cumulative_limit"] == limit
        and report["billing"] == cost
        and cost["tokens"] + cost["estimated_reserve"] <= limit,
        "changed v5 usage",
    )
    return report


def audit_inputs(items):
    """Verify v5 public coverage without applying a newer release identifier."""
    audit_file, links_file = OUT / "peer_v5_check.json", BASE / "public_links.json"
    audit, links = read(audit_file), read(links_file)
    require(
        audit["kind"] == "offline interface validation only"
        and audit["code"] == CODE
        and audit["protocol"] == PROTOCOL
        and audit["provider_calls"] == links["provider_calls"] == 0
        and links["dataset"] == DATASET
        and links["window_workdays"] == WINDOW
        and links["index_sha256"] == file_hash(SCRIPTS / "peer_index.py")
        and links["audit_sha256"] == file_hash(SCRIPTS / "peer_audit.py")
        and set(audit["scenarios"]) == set(links["scenarios"]) == set(ORGS),
        "wrong v5 public audit",
    )
    for org in ORGS:
        db = items[f"{org}/0"][0]
        a, s = audit["scenarios"][org], links["scenarios"][org]
        require(
            s["public_sha256"] == a["public_hash"] == db.meta["database"]
            and a["counts"] == dict.fromkeys(METHODS, 5000)
            and a["source"] == db.meta["counts"]
            and s["public_rows"]["employee_days"] == a["source"]["days"] == 5000
            and s["editor_context"]["edit_rows"] == a["source"]["edits"],
            "wrong v5 public inputs",
        )
    return dict(
        interface_sha256=file_hash(audit_file),
        links_sha256=file_hash(links_file),
        provider_calls=0,
        paths={o: v["counts"] for o, v in audit["scenarios"].items()},
    )


async def replay_records(items):
    """Check the original plan and all turns, including the delivered tool pages."""
    from .peer_trial import plan

    report = check_archive()
    require(read(ROOT / "plan.json") == plan(items), "changed v5 inputs")
    require(audit_inputs(items) == report["audit"], "changed v5 coverage")
    records = read(ROOT / "predictions.json")
    client = _client(ROOT)
    turns = []
    for (case, (db, window)), saved in zip(items.items(), records, strict=True):
        fresh = await decide(client, db, window, "morpheus", protocol=PROTOCOL)
        expected = dict(case=case, method="morpheus", view=digest(window), **fresh)
        require(digest(saved) == digest(expected), f"v5 replay mismatch: {case}")
        review = fresh["review"]
        require(
            2 <= len(fresh["queries"]) <= 4
            and all(p == PHASE for p, _ in fresh["queries"])
            and 1 <= review["pages"] <= 9
            and len(fresh["tools"])
            == review["pages"]
            == sum(len(c["delivered"]) for c in review["coverage"])
            and set(fresh["tools"]) <= set(TOOLS),
            "wrong v5 evidence accounting",
        )
        turns.extend(key for _, key in fresh["queries"])
    responses = load_rows(ROOT / "responses.jsonl")
    trace = dict(
        phases=dict(Counter(r["phase"] for r in responses)),
        prompts=sorted({digest(r["system"]) for r in responses}),
        accepted=len(responses),
        failed_attempts=report["billing"]["requests"] - len(responses),
    )
    require(
        len(records) == report["verified"]["count"]
        and set(turns) == set(client.saved)
        and trace == report["verified"]["trace"],
        "incomplete v5 replay",
    )
    return records


def replay_peer():
    """Return 14 verified Morpheus decisions by case ID without opening labels."""
    from .peer_trial import inputs

    with _settings(), ExitStack() as stack:
        records = asyncio.run(replay_records(inputs(stack)))
    return dict(
        count=len(records), provider_calls=0, records={r["case"]: r for r in records}
    )
