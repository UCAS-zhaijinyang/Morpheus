"""Freeze or verify an offline, replayable release. Never resolve credentials or call models."""

import argparse
import asyncio
from collections import Counter
from datetime import datetime, timezone
from importlib.metadata import version
import json
import platform
from pathlib import Path

from src.morpheus.model.experiment import ALTERNATIVES, PRIMARY, EVALUATORS
from .evidence import MAX_PAGES, MAX_ROUNDS
from .behavior import PHASE, SOURCE_PHASE, PROTOCOL, TOOLS as TOOLS_INDEX, PREVIEW_CHARS
from .dataset import Corpus, OUT
from .public import (
    HERE,
    ROOT,
    ORGS,
    METHODS,
    WINDOW,
    file_hash,
    digest,
    write,
)
from .run import code_hash, config, protocol_files, replay, results, usage, cohort
from .score import employee_folds
from .views import PAGE


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_text())


def source_hashes():
    paths = protocol_files() + [
        HERE / "audit.py",
        HERE / "score.py",
        HERE / "pipeline.py",
        HERE / "acceptance.py",
        *(
            HERE.parent / "itd" / f"{name}.py"
            for name in ("project", "evaluate", "evidence")
        ),
        *(
            ROOT / "mole/mole" / name
            for name in ("audit/schema.py", "llm/base.py", "monitors/base.py")
        ),
    ]
    return {str(p.relative_to(ROOT)): file_hash(p) for p in sorted(paths)}


def check_audit(report, corpora):
    require(
        report.get("kind") == "offline interface validation only"
        and report.get("provider_calls") == 0
        and report.get("code") == code_hash()
        and report.get("protocol") == PROTOCOL
        and set(report["scenarios"]) == set(ORGS),
        "missing or stale offline audit",
    )
    for org, db in corpora.items():
        info = report["scenarios"][org]
        require(
            info["public_hash"] == db.meta["database"]
            and info["counts"] == dict.fromkeys(METHODS, 5000)
            and info["source"] == db.meta["counts"]
            and info["source"]["days"] == 5000,
            f"incomplete offline check for {org}",
        )


def trace_checks(predictions, requests, responses, model):
    """Join every replayed turn to exactly one accepted HTTP record."""
    refs = set()
    for (_, day, method), row in predictions.items():
        phases = [p for p, _ in row["queries"]]
        refs.update(tuple(query) for query in row["queries"])
        if method == "sequential":
            require(
                phases
                == ["indexed.summary"] * min(day, WINDOW - 1) + ["indexed.sequential"],
                "incorrect historical updates",
            )
        elif method == "rlm":
            require(
                2 <= len(phases) <= 4 and set(phases) == {"indexed.rlm"},
                "RLM turn limit",
            )
        else:
            review = row["review"]
            conduct = review["behavior"]
            sources = int(row["score"] >= 0.50)
            n = len(phases) - sources
            require(
                1 <= n <= MAX_ROUNDS
                and phases == [PHASE] * n + [SOURCE_PHASE] * sources
                and conduct["adjudicated"] == bool(sources)
                and set(conduct["assessments"]) == set(conduct["aliases"])
                and conduct["displayed"] == len(conduct["aliases"])
                and conduct["linked"] == conduct["displayed"] + conduct["omitted"]
                and conduct["omitted"] >= 0
                and (sources or not row["candidates"])
                and 0 <= review["pages"] <= MAX_PAGES
                and review["pages"]
                == sum(len(c["delivered"]) for c in review["coverage"])
                and len(row["tools"]) == review["pages"]
                and set(row["tools"]) <= set(TOOLS_INDEX),
                "invalid evidence accounting",
            )
    require(
        all(
            r["model"] == model
            and r.get("backend") in (None, model)
            and r["elapsed_ms"] >= 0
            and r["started_ms"] > 0
            for r in requests
        ),
        "wrong model or missing timing",
    )
    good = [r for r in requests if r.get("valid")]
    require(
        all(r["http"] == 200 and r.get("backend") == model for r in good),
        "unverified model response",
    )

    def key(r):
        return (r["phase"], r["hash"], r["attempt"], r["request_hash"])

    require(
        Counter(map(key, good)) == Counter(map(key, responses))
        and len(refs) == len(responses)
        and refs == {(r["phase"], r["hash"]) for r in responses},
        "unmatched request, cache entry or decision",
    )
    return {
        "phases": dict(Counter(r["phase"] for r in good)),
        "prompts": sorted({digest(r["system"]) for r in responses}),
        "accepted": len(good),
        "failed_attempts": len(requests) - len(good),
    }


def inspect_org(folder, db, model):
    saved = read(folder / "config.json")
    current = config(db, True, model=model)
    require(dict(saved, code=current["code"]) == current, "pilot settings changed")
    # This reruns the algorithms and checks every concrete POST body, including
    # retry settings. A previous capture's true hash remains in its original seal.
    asyncio.run(replay(db, folder, True))
    seal = read(folder / "frozen.json")
    rows = results(folder / "predictions.jsonl")
    require(
        set(rows) == {(u, d, m) for u, d in cohort(db, True) for m in METHODS}
        and len(rows) == seal["decisions"] == 6
        and usage(folder) == seal["usage"],
        "incomplete or modified pilot",
    )
    requests, responses = [
        list(map(json.loads, (folder / f"{name}.jsonl").read_text().splitlines()))
        for name in ("requests", "responses")
    ]
    stats = trace_checks(rows, requests, responses, model)
    paths = [
        folder / name
        for name in (
            "config.json",
            "frozen.json",
            "replayed.json",
            "predictions.jsonl",
            "requests.jsonl",
            "responses.jsonl",
        )
    ]
    origin = folder / "reuse.json"
    if origin.exists():
        previous = read(origin)
        require(previous["source"].isidentifier(), "invalid import path")
        older = OUT / "pilot" / previous["source"] / db.org
        before = read(older / "config.json")
        require(
            older != folder
            and before["code"] == previous["code"]
            and dict(before, code=current["code"]) == current,
            "mixed pilot imports",
        )
        paths.append(origin)
        for name, checksum in previous["hashes"].items():
            require(
                Path(name).name == name and file_hash(older / name) == checksum,
                "changed import",
            )
            paths.append(older / name)
        hashes = set(previous["reused"])

        def imported(name):
            return [
                r
                for r in map(json.loads, (older / name).read_text().splitlines())
                if r["request_hash"] in hashes and r.get("valid", True)
            ]

        reused = imported("requests.jsonl")
        require(
            len(reused) == len(hashes)
            and [r["request_hash"] for r in reused] == previous["reused"]
            and reused == requests[: len(reused)]
            and imported("responses.jsonl") == responses[: len(reused)],
            "reused requests or responses changed",
        )
    return dict(
        captured_code=saved["code"],
        verified_code=current["code"],
        decisions=len(rows),
        usage=seal["usage"],
        **stats,
        artifacts={str(p.relative_to(OUT)): file_hash(p) for p in paths},
    )


def spec(corpora):
    return dict(
        protocol=PROTOCOL,
        code=code_hash(),
        files=source_hashes(),
        models=list(EVALUATORS),
        window=WINDOW,
        threshold=0.5,
        methods=list(METHODS),
        rlm_turns=4,
        evidence_rounds=MAX_ROUNDS,
        evidence_pages=MAX_PAGES,
        peer_preview_chars=PREVIEW_CHARS,
        page_chars=PAGE,
        tools=TOOLS_INDEX,
        temperature=0,
        effort="low",
        python=platform.python_version(),
        packages={
            p: version(p) for p in ("httpx", "python-dotenv", "scikit-learn", "numpy")
        },
        scenarios={
            org: dict(
                source=digest(db.meta),
                database=db.meta["database"],
                employees=len(db.users),
                folds=digest(employee_folds(org, db.users)),
                pilot=[[u, d] for u, d in cohort(db, True)],
            )
            for org, db in corpora.items()
        },
    )


def location(internal):
    return (
        OUT
        / "releases"
        / code_hash()
        / ("internal.json" if internal else "external.json")
    )


def freeze(names, internal=False):
    models = (PRIMARY,) if internal else ALTERNATIVES
    require(
        len(names) == len(models)
        and len(set(names)) == len(names)
        and all(n.isidentifier() for n in names),
        "expected independent pilot names",
    )
    if internal:
        verify_release(ALTERNATIVES[0])
    corpora = {org: Corpus(org) for org in ORGS}
    audit = read(OUT / "behavior_v6_check.json")
    check_audit(audit, corpora)
    pilots = {}
    for model, name in zip(models, names, strict=True):
        pilots[model] = dict(
            name=name,
            scenarios={
                org: inspect_org(OUT / "pilot" / name / org, db, model)
                for org, db in corpora.items()
            },
        )
    body = dict(spec=spec(corpora), audit=digest(audit), pilots=pilots)
    path = location(internal)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        require(
            read(path)["release"] == digest(body),
            "existing release differs, keep its evidence",
        )
    else:
        write(
            path,
            dict(
                created=datetime.now(timezone.utc).isoformat(),
                release=digest(body),
                **body,
            ),
        )
    return verify_release(models[0])


def verify_release(model):
    require(model in EVALUATORS, "unsupported model")
    corpora = {org: Corpus(org) for org in ORGS}
    expected = spec(corpora)
    audit = read(OUT / "behavior_v6_check.json")
    check_audit(audit, corpora)
    for internal in [False, True] if model == PRIMARY else [False]:
        path = location(internal)
        require(
            path.is_file(),
            f"no verified {'internal' if internal else 'external'} release for this code",
        )
        receipt = read(path)
        body = {k: receipt[k] for k in ("spec", "audit", "pilots")}
        require(
            digest(body) == receipt["release"]
            and receipt["spec"] == expected
            and receipt["audit"] == digest(audit),
            "code, configuration or audit changed",
        )
        require(
            set(receipt["pilots"]) == ({PRIMARY} if internal else set(ALTERNATIVES)),
            "incomplete model coverage",
        )
        for pilot in receipt["pilots"].values():
            require(set(pilot["scenarios"]) == set(ORGS), "missing pilot scenario")
            for info in pilot["scenarios"].values():
                require(
                    info["decisions"] == 6
                    and info["verified_code"] == expected["code"]
                    and bool(info["artifacts"]),
                    "missing decisions or verification",
                )
                for name, checksum in info["artifacts"].items():
                    p = (OUT / name).resolve()
                    require(
                        p.is_relative_to((OUT / "pilot").resolve())
                        and file_hash(p) == checksum,
                        "pilot evidence changed",
                    )
        print(path.name, "verified", receipt["release"])
    return path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--external", nargs=2, metavar=("GLM_PILOT", "MINIMAX_PILOT"))
    modes.add_argument("--internal", metavar="DEEPSEEK_PILOT")
    modes.add_argument("--check", choices=EVALUATORS)
    args = parser.parse_args()
    if args.check:
        verify_release(args.check)
    elif args.internal:
        freeze([args.internal], True)
    else:
        freeze(args.external)
