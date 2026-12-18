"""Preserve first-pass failures. Repair syntax only on unmatched control turns.

The envelope explains field types and the permitted namespaces. We never add
answers, select a source, or change what an investigator is allowed to cite.
"""

import argparse
import asyncio
import json
from pathlib import Path

from .development import CASES, FOLDER, METHODS, MODEL, make_case
from .gateway import Gateway, Quota, cache_key
from .tagged import PHASE
from .public import digest, file_hash, write
from .run import Replay, code_hash, configure

SUB = FOLDER / "format_check"
NOTE = """
Schema reminder for this single-task fixture. Every event reference must be a JSON string,
one of 1.1 through 1.10 (include quotes). For QUERY, the task field is integer 1, offset
is integer 0, and an event ref is a separate string. Omit unknown fields. FINAL citations
are event refs only. For a candidate, employee must be an employee ID, read must be one
of the cited event refs, and edit must be a returned edit ref associated with that read.
Only a direct employee prompt can be cited with edit set to JSON null. No editor can be
inferred from a service name. If no nomination has valid supporting references, leave
the candidate list empty. Do not add a query to FINAL."""
CAP = 70000


class ControlGateway:
    def __init__(self, archive, secondary=None):
        self.archive = archive
        self.secondary = secondary

    async def request(self, phase, system, data, valid, audit):
        key = cache_key(MODEL, phase, system, data)
        if key in self.archive.saved or self.secondary is None:
            return await self.archive.request(phase, system, data, valid, audit)
        if phase != PHASE:
            raise ValueError("unexpected missing control phase")
        return await self.secondary.request(phase, system + NOTE, data, valid, audit)


async def compute(client, allow_missing=False):
    from .run import decide

    rows = []
    for i in range(len(CASES)):
        for method in METHODS:
            try:
                r = await decide(client, *make_case(i), method)
            except KeyError as exc:
                if not allow_missing:
                    raise
                rows.append(dict(index=i, method=method, missing=exc.args[0]))
            else:
                rows.append(dict(index=i, method=method, **r))
    return rows


def review(rows):
    results = []
    for row in rows:
        name, positive, source = CASES[row["index"]]
        record = dict(
            case=name, method=row["method"], expected=positive, expected_editor=source
        )
        if "missing" in row:
            record.update(valid=False, alert=None, score=None, ranked=None)
        else:
            record.update(
                valid=True,
                score=row["score"],
                alert=row["score"] >= 0.50,
                ranked=[c["employee"] for c in row.get("candidates", [])],
            )
        results.append(record)
    return results


async def main(live):
    configure()
    original = json.loads((FOLDER / "plan.json").read_text())
    assert original["code"] == code_hash() and original["fixture"] == file_hash(
        Path(__file__).with_name("development.py")
    )
    assert original["inputs"] == [
        digest([db.edits, w]) for db, w in map(make_case, range(7))
    ]
    base = Replay(FOLDER, MODEL)
    primary = await compute(ControlGateway(base), True)
    failed = {r["missing"] for r in primary if "missing" in r}
    invalid = {
        r["hash"]
        for r in map(json.loads, (FOLDER / "requests.jsonl").read_text().splitlines())
        if r.get("valid") is False
    }
    assert failed and failed <= invalid
    write(
        FOLDER / "initial_verification.json",
        dict(rows=review(primary), replayed=sum("score" in r for r in primary)),
    )
    print(
        "Original controls:",
        sum("score" in r for r in primary),
        "valid,",
        len(failed),
        "distinct invalid turns",
        flush=True,
    )
    SUB.mkdir(exist_ok=True)
    plan = dict(
        scope="development syntax recovery only",
        code=code_hash(),
        note=digest(NOTE),
        budget=CAP,
        requests=file_hash(FOLDER / "requests.jsonl"),
        responses=file_hash(FOLDER / "responses.jsonl"),
        failed=sorted(failed),
    )
    spec = SUB / "plan.json"
    if spec.exists():
        assert json.loads(spec.read_text()) == plan
    else:
        write(spec, plan)
    path = SUB / "predictions.json"
    if live and not path.exists():
        gateway = Gateway(SUB, MODEL, Quota(CAP, SUB.glob("requests.jsonl")))
        try:
            write(path, await compute(ControlGateway(base, gateway)))
        finally:
            await gateway.http.aclose()
    repeated = await compute(ControlGateway(base, Replay(SUB, MODEL)))
    assert repeated == json.loads(path.read_text())
    for before, after in zip(primary, repeated, strict=True):
        assert "missing" in before or before == after
    write(
        SUB / "verification.json",
        dict(
            replayed=len(repeated),
            rows=review(repeated),
            predictions=file_hash(path),
            responses=file_hash(SUB / "responses.jsonl"),
        ),
    )
    print("Replayed", len(repeated), "with separate format recovery")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--live", action="store_true")
    asyncio.run(main(p.parse_args().live))
