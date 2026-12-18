"""Read-only replay of the frozen tagged-v3 development cohorts.

Recreate v3 prompts, queries and judgments with the compatibility adapters and
saved responses. Apply only the new evidence and incident gates to the original
proposals. No v4 model decisions are generated and no files are updated.
"""

import asyncio
from collections import Counter
from contextlib import contextmanager
import csv
import json
import os
from pathlib import Path

from . import development as hand, native_fixtures as native
from .dataset import BUNDLE, Corpus, DATASET, OUT
from .joint_report import PILOT, summarize
from .pipeline import DETECTION_COUNTS, pipeline_counts
from .public import METHODS, ORGS, digest, file_hash
from .run import Replay, TAGGED_V3, cohort, configure, decide, results
from .score import truth
from .source_review import review_source
from .tagged import TaggedInvestigation
from .validate_tagged import Reuse

CODE = "5f9e896b45a7b7f62e10214fa0ec1df92f80ed350c95516d6263766ae02467ed"
BASE = OUT / TAGGED_V3
MODEL = "minimax-m3.1-flash"
THRESHOLD = 0.5
# Pin immutable evidence outside the archive as well as checking the internal seals.
SOURCE_INDEX = "e0ddc9bc42a41393ba56d78802306d83d4e6a75c52588d6ff33773538d85d634"
CAPTURE = "df7fde0c2427ecafc62baa1cbf1140f5222965f6531606593b03fb4a2ca3f957"
REFERENCES = "d006cbb41b892bd2ba4e965a85f02b4279db8f635fa5b551b75c9d7cfa5c3ed6"


def _read(path):
    return json.loads(path.read_text())


def _check(condition, message):
    if not condition:
        raise ValueError(message)


def _check_archive():
    _check(DATASET == "activity-actions-v3", "tagged-v3 historical release required")
    source = BASE / "source" / CODE
    index = source / "checksums.json"
    _check(file_hash(index) == SOURCE_INDEX, "archived source index changed")
    for name, checksum in _read(index).items():
        _check(file_hash(source / name) == checksum, "archived source changed")
    # The snapshots are evidence, never an import path or executable input.
    files = [
        *(OUT / "pilot" / PILOT).glob("*/*.json*"),
        *(BASE / "validation").glob("*/*.json*"),
        *(BASE / "development/minimax_final").glob("*.json*"),
        BASE / "native_cases/manifest.json",
        OUT / "tagged_v3_check.json",
        BASE / "joint_summary.json",
    ]
    _check(
        digest({str(p.relative_to(OUT)): file_hash(p) for p in files}) == CAPTURE,
        "archived captures or verification records changed",
    )


@contextmanager
def _settings():
    keys = (
        "SEQ_WINDOW_DAYS",
        "JUDGE_MAX_EVENTS",
        "JUDGE_ARG_CHARS",
        "JUDGE_TODAY_ARG_CHARS",
        "JUDGE_EMPTY_RETRIES",
    )
    old = {k: os.environ.get(k) for k in keys}
    try:
        configure()
        yield
    finally:
        for key, value in old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _client(path):
    """Check accepted HTTP pairs before constructing an offline-only Replay."""

    def key(r):
        return r["phase"], r["hash"], r["request_hash"], r["attempt"]

    with (path / "requests.jsonl").open() as stream:
        accepted = [q for q in map(json.loads, stream) if q.get("valid")]
    with (path / "responses.jsonl").open() as stream:
        responses = list(map(json.loads, stream))
    _check(
        all(r["http"] == 200 and r["model"] == r["backend"] == MODEL for r in accepted)
        and Counter(map(key, accepted)) == Counter(map(key, responses))
        and len({r["hash"] for r in responses}) == len(responses),
        "unpaired archived response",
    )
    return Replay(path, MODEL)


def qualify(investigation, decision):
    """Preserve original order and all rejections. Never fill an empty source list."""
    checks = []
    for candidate in decision["candidates"]:
        source = review_source(investigation, candidate, decision["citations"])
        disposition = "no_incident" if decision["score"] < THRESHOLD else source
        checks.append(dict(proposal=candidate, source=source, disposition=disposition))
    return checks


async def _replay_case(case, db, window, client, saved, historical=False):
    """Reconstruct the exact v3 investigation, retaining its disclosure ledger."""
    inv = TaggedInvestigation(db, window)
    methods = {}
    for method in METHODS:
        if method == "morpheus":
            fresh = await inv.run(client)
        else:
            fresh = await decide(client, db, window, method, protocol=TAGGED_V3)
        if historical:
            expected = dict(
                org=db.org,
                user=window[-1]["user"],
                day=window[-1]["day"],
                method=method,
                view=digest(window),
                **fresh,
            )
        else:
            expected = dict(case=case, method=method, **fresh)
        _check(expected == saved[method], f"archived replay mismatch: {case}/{method}")
        methods[method] = fresh
    return dict(
        case=case,
        user=window[-1]["user"],
        day=window[-1]["day"],
        methods=methods,
        checks=qualify(inv, methods["morpheus"]),
    )


async def _historical():
    rows = []
    audit = _read(OUT / "tagged_v3_check.json")
    _check(
        audit["code"] == CODE
        and audit["protocol"] == TAGGED_V3
        and not audit["provider_calls"],
        "wrong archived audit",
    )
    for org in ORGS:
        db = Corpus(org)
        try:
            folder = OUT / "pilot" / PILOT / org
            cfg = _read(folder / "config.json")
            _check(
                cfg["code"] == CODE
                and cfg["protocol"] == TAGGED_V3
                and cfg["model"] == MODEL
                and cfg["threshold"] == THRESHOLD
                and cfg["source"] == digest(db.meta)
                and audit["scenarios"][org]["public_hash"] == db.meta["database"],
                "different historical inputs or configuration",
            )
            predictions = results(folder / "predictions.jsonl")
            client = _client(folder)
            for user, day in cohort(db, True):
                expected = {m: predictions.pop((user, day, m)) for m in METHODS}
                row = await _replay_case(
                    f"{org}/{day}",
                    db,
                    db.window(user, day),
                    client,
                    expected,
                    historical=True,
                )
                row["person_day"] = db.con.execute(
                    "SELECT key FROM days WHERE user=? AND day=?", (user, day)
                ).fetchone()[0]
                rows.append(row)
            _check(not predictions, "extra archived prediction")
        finally:
            db.con.close()
    return rows


async def _controls(kind):
    folder = BASE / "validation" / kind
    plan = _read(folder / "plan.json")
    _check(
        plan["code"] == CODE
        and plan["threshold"] == THRESHOLD
        and plan["model"] == MODEL,
        "unexpected control protocol",
    )
    original = None
    if kind == "hand":
        cases = [str(i) for i in range(len(hand.CASES))]
        original = _client(BASE / "development/minimax_final")
    else:
        cases = native.CASE_IDS
    client = Reuse(original, _client(folder))
    saved = _read(folder / "predictions.json")
    _check(
        [(r["case"], r["method"]) for r in saved]
        == [(case, m) for case in cases for m in METHODS],
        "control cohort changed",
    )
    rows = []
    for i, case in enumerate(cases):
        db, window = hand.make_case(i) if kind == "hand" else native.make_case(i)
        _check(
            digest([db.edits, window]) == plan["inputs"][i],
            "control observations changed",
        )
        expected = {r["method"]: r for r in saved if r["case"] == case}
        rows.append(await _replay_case(case, db, window, client, expected))
    return rows


async def _replay():
    return dict(
        historical=await _historical(),
        hand=await _controls("hand"),
        native=await _controls("native"),
    )


def _references(cohorts):
    """The independent reference join occurs after predictions and gates are frozen."""
    paths = {o: BUNDLE / o / "person_day_dataset/person_day_labels.csv" for o in ORGS}
    _check(
        digest({o: file_hash(p) for o, p in paths.items()}) == REFERENCES,
        "archived employee-day labels changed",
    )
    refs = {"historical": {}, "hand": {}, "native": {}}
    for org, path in paths.items():
        with path.open(newline="") as stream:
            labels = {row["person_day_id"]: row for row in csv.DictReader(stream)}
        for row in cohorts["historical"]:
            if row["case"].split("/")[0] == org:
                ref = labels[row["person_day"]]
                _check(row["user"] == ref["employee_id"], "mismatched employee")
                refs["historical"][row["case"]] = truth(ref)
    for i, (_, gold, author) in enumerate(hand.CASES):
        refs["hand"][str(i)] = dict(gold=int(gold), author=author)
    path = native.FOLDER / "sealed/labels.csv"
    _check(
        file_hash(path) == _read(native.FOLDER / "manifest.json")["labels_sha256"],
        "archived native labels changed",
    )
    with path.open(newline="") as stream:
        for row in csv.DictReader(stream):
            refs["native"][row["case"]] = dict(
                gold=int(row["gold"]), author=row["author"] or None
            )
    return refs


def _summary(rows, references, apply_gate):
    cases, scoring = [], []
    for row in rows:
        case, methods = row["case"], row["methods"]
        ref = references[case]
        if apply_gate:
            qualified = [
                q["proposal"] for q in row["checks"] if q["disposition"] == "supported"
            ]
            methods = dict(
                methods, morpheus=dict(methods["morpheus"], candidates=qualified)
            )
        scoring.append(
            dict(org=case, user=row["user"], day=row["day"], methods=methods, **ref)
        )
        cases.append(
            dict(
                case=case,
                gold=ref["gold"],
                author=ref["author"],
                scores={m: methods[m]["score"] for m in METHODS},
                nominated=[q["employee"] for q in methods["morpheus"]["candidates"]],
            )
        )
    return summarize(pipeline_counts(scoring), cases)


def review_archive():
    """Replay 18 historical, 21 handwritten and 24 stub judgments, entirely in memory."""
    _check_archive()
    with _settings():
        cohorts = asyncio.run(_replay())
    refs = _references(cohorts)
    old = _read(BASE / "joint_summary.json")
    report = dict(
        protocol=TAGGED_V3,
        code=CODE,
        model=MODEL,
        threshold=THRESHOLD,
        provider_calls=0,
        replayed_decisions=0,
        audit=old["audit"],
        capture_sha256=CAPTURE,
        review_sha256=file_hash(Path(__file__).with_name("source_review.py")),
        scope="Retrospective evidence and incident gate on frozen v3 proposals only. No v4 inference.",
    )
    for kind, rows in cohorts.items():
        before = _summary(rows, refs[kind], False)
        after = _summary(rows, refs[kind], True)
        # _check_archive pins the complete original file. Compare only current
        # detection columns for MOLE, retaining every source check for Morpheus.
        original = old[kind]["methods"]
        detection = (*DETECTION_COUNTS, "true_negatives", "precision", "recall", "f1")
        expected = {
            m: stats if m == "morpheus" else {k: stats[k] for k in detection}
            for m, stats in original.items()
        }
        _check(
            before["rows"] == old[kind]["rows"] and before["methods"] == expected,
            f"archived {kind} scores changed",
        )
        checks = [x for row in rows for x in row["checks"]]
        reasons = Counter(c["disposition"] for c in checks)
        n = len(rows) * len(METHODS)
        report[kind] = dict(
            before=before,
            after=after,
            reasons=dict(reasons),
            source_reasons=dict(Counter(c["source"] for c in checks)),
            proposals=len(checks),
            retained=reasons["supported"],
            replayed_decisions=n,
        )
        report["replayed_decisions"] += n
    _check(report["replayed_decisions"] == 63, "incomplete archived cohort")
    return report


if __name__ == "__main__":
    print(json.dumps(review_archive(), indent=2, ensure_ascii=False))
