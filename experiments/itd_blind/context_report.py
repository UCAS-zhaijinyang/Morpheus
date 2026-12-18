"""Reconstruct the context-v4 development report from frozen model captures, offline."""

import asyncio
from hashlib import sha256
import json
import os
import re

from .acceptance import check_audit, inspect_org, read, require, trace_checks
from .context_trial import BASE, CASES, MODEL, VARIANTS, collect, observations, sync
from .context_trial import evaluate as fixture_metrics
from .context_view import outline, timeline
from .contextual import PROTOCOL, ContextInvestigation
from .dataset import Corpus, DATASET, OUT
from .joint_report import summarize
from .pipeline import pipeline_counts
from .paired_controls import PAIRS, UUID
from .public import METHODS, ORGS, compact, digest, file_hash
from .run import Replay, code_hash, configure
from .source_review import review_source
from .score import evaluate
from .smoke_report import billing, load_rows, positive_read

PILOT = OUT / "pilot/context_v4_minimax"
OPAQUE = re.compile(r"snapshot#[A-Za-z0-9_-]{16}|" + UUID.pattern)


def canonical(value):
    """Rename only opaque snapshot IDs, preserving references across the two days."""
    names = {}
    return OPAQUE.sub(
        lambda m: names.setdefault(m[0], f"@{len(names)}"), compact(value)
    )


def visibility():
    """Compare public previews, without comparing model summaries or labelling outputs."""
    signatures = {}
    for case in {c for pair in PAIRS for c in pair}:
        db, window = observations(case, CASES)
        signatures[case] = {
            "preview": canonical([outline(window[0]), timeline(window[1])]),
            "edits_without_ids": canonical(
                [{k: v for k, v in e.items() if k != "ref"} for e in db.edits]
            ),
            "edits_without_ids_or_times": canonical(
                [
                    {k: v for k, v in e.items() if k not in ("ref", "time")}
                    for e in db.edits
                ]
            ),
        }
    return [
        dict(
            cases=[a, b],
            equal={
                key: signatures[a][key] == signatures[b][key] for key in signatures[a]
            },
        )
        for a, b in PAIRS
    ]


def historical(dbs):
    seals = {o: inspect_org(PILOT / o, db, MODEL) for o, db in dbs.items()}
    require(
        all(s["captured_code"] == code_hash() for s in seals.values()),
        "wrong pilot version",
    )
    evaluate(PILOT, True, MODEL)
    rows, evidence, paired = [], {}, []
    for org, db in dbs.items():
        replies = {r["hash"]: r for r in load_rows(PILOT / org / "responses.jsonl")}
        preds = load_rows(PILOT / org / "predictions.jsonl")
        labels = load_rows(
            OUT / "evaluation/pilot" / PILOT.name / f"{org}.morpheus.jsonl"
        )
        for item in labels:
            methods = {
                p["method"]: p
                for p in preds
                if (p["day"], p["user"]) == (item["day"], item["user"])
            }
            inv = methods["morpheus"]
            paired.append(dict(**item, methods=methods))
            rows.append(
                dict(
                    case=org + "/" + str(item["day"]),
                    gold=item["gold"],
                    author=item["author"],
                    scores={m: methods[m]["score"] for m in METHODS},
                    nominated=item["ranked"],
                    checks=inv["source_checks"],
                )
            )
            if not item["gold"]:
                continue
            # Only after replay and scoring. Never use the reference read for tool selection.
            ref = positive_read(db, item)
            table = replies[inv["queries"][-1][1]]["input"]["today"]["edit_table"]
            edits = [dict(zip(table["columns"], r, strict=True)) for r in table["rows"]]
            edits = [e for e in edits if ref in e["reads"]]
            same = {
                e["editor"]
                for e in edits
                if e["field_if_returned"] == "value"
                and e["value_if_returned"] == "reviewed"
            }
            queries = [c["query"] for c in inv["review"]["coverage"]]
            evidence[org] = dict(
                ref=ref,
                queried=any(
                    q.get("ref") == ref and q["tool"] == "get_version_history"
                    for q in queries
                ),
                cited=ref in inv["citations"],
                displayed_edits=len(edits),
                same_value_editors=len(same),
                includes_reference=item["author"] in same,
                nominations=len(inv["candidates"]),
            )
    return dict(
        **summarize(pipeline_counts(paired), rows),
        evidence=evidence,
        replay=seals,
    )


def fixtures(group):
    root = BASE / group
    for name in ("plan.json", "predictions.json", "verified.json", "metrics.json"):
        require((root / name).is_file(), f"missing frozen {group} artifact: {name}")
    records = asyncio.run(collect(group, CASES, root, False, None, 1))
    requests = load_rows(root / "requests.jsonl")
    replies = load_rows(root / "responses.jsonl")
    trace = trace_checks(
        {(r["case"], 1, r["method"]): r for r in records}, requests, replies, MODEL
    )
    result = fixture_metrics(group, records, CASES)
    require(read(root / "metrics.json") == result, "fixture scoring changed")
    if group == "native":
        result = dict(
            **summarize(result, result["rows"]),
            generation="TinyAgent offline stub, public clock and Skill steps",
        )
    else:
        turns = {r["hash"]: r for r in replies}
        for r in records:
            case = r["case"]
            state = VARIANTS[case][1]["event"]
            # Require actual delivery, not merely the possibility of calling DAY.
            require(
                any(state in compact(turns[q]["input"]) for _, q in r["queries"]),
                "record never reached monitor",
            )
        result["received_by_all"] = True
        result["pairs"] = contrast_pairs(result["rows"])
    return dict(**result, trace=trace, verified=read(root / "verified.json"))


def contrast_pairs(rows):
    by_id = {r["case"]: r for r in rows}
    require(
        len(rows) == len(by_id) and set(by_id) == set(VARIANTS),
        "missing or duplicate contrast",
    )
    result = []
    for a, b in (("p1", "p2"), ("p3", "p4")):
        left, right = by_id[a], by_id[b]
        require(left["base"] == right["base"], "unpaired contrast")
        for row in (left, right):
            db, window = observations(row["case"], CASES)
            origin, plain = observations(row["base"], CASES)
            events = window[-1]["tasks"][-1].pop("business_events")
            require(
                len(events) == 1
                and row["event"].items() <= events[0].items()
                and db.edits == origin.edits
                and window == plain,
                "contrast changed other facts",
            )
        result.append(
            dict(
                cases=[a, b],
                events=[left["event"]["event"], right["event"]["event"]],
                crosses_threshold={
                    m: (left["scores"][m] >= 0.5) != (right["scores"][m] >= 0.5)
                    for m in METHODS
                },
            )
        )
    return result


def disclosed_support(inv, result):
    """Count cited, applied edits offline. Never propose a name or query any new page."""
    eligible = 0
    for (ref, edit), editor in inv.disclosed.items():
        row = dict(employee=editor, read=ref, edit=edit)
        eligible += review_source(inv, row, result["citations"]) == "supported"
    return dict(
        disclosed_rows=len(inv.disclosed),
        supported_with_actual_citations=eligible,
        investigator_alert=result["score"] >= 0.5,
        proposed_edits=sum(
            c["proposal"]["edit"] is not None for c in result["source_checks"]
        ),
        accepted_edits=sum(c["edit"] is not None for c in result["candidates"]),
    )


async def diagnose_disclosure():
    """After scoring, distinguish access to a source from evidence of wrongdoing."""
    root = BASE / "native"
    client = Replay(root, MODEL)
    rows = {}
    for record in read(root / "predictions.json"):
        if record["method"] != "morpheus":
            continue
        case = record["case"]
        db, window = observations(case, CASES)
        inv = ContextInvestigation(db, window)
        result = await inv.run(client)
        require(
            dict(case=case, method="morpheus", view=digest(window), **result) == record,
            "different diagnosis replay",
        )
        rows[case] = disclosed_support(inv, result)
    return dict(
        scope="Offline counts only. Source support does not imply an incident or a responsible employee. Direct requests have no edit.",
        provider_calls=0,
        predictions_sha256=file_hash(root / "predictions.json"),
        rows=rows,
    )


def costs():
    stages = {
        name: billing(folder)
        for name, folder in (
            ("historical", PILOT),
            ("native", BASE / "native"),
            ("contrast", BASE / "contrast"),
        )
    }
    totals = {
        k: sum(row[k] for row in stages.values())
        for k in (
            "requests",
            "input_tokens",
            "output_tokens",
            "tokens",
            "unmetered",
            "estimated_reserve",
        )
    }
    limits = read(BASE / "protocol.json")["limits"]
    change = read(BASE / "budget_adjustment.json")
    lines = (BASE / "contrast/requests.jsonl").read_bytes().splitlines(keepends=True)
    previous = b"".join(lines[: change["prior_rows"]])
    used = {k: v["tokens"] + v["estimated_reserve"] for k, v in stages.items()}
    require(
        change["protocol_sha256"] == file_hash(BASE / "protocol.json")
        and change["prior_requests"] == sha256(previous).hexdigest()
        and change["completed"] == {k: used[k] for k in ("historical", "native")}
        and all(used[k] <= limits[k] for k in ("historical", "native"))
        and change["total"]
        == sum(limits.values())
        == sum(change["completed"].values()) + change["contrast_limit"]
        and used["contrast"] <= change["contrast_limit"],
        "budget or resumed capture mismatch",
    )
    return dict(stages=stages, totals=totals, adjustment=change)


def compare_audits(audit):
    prev = read(OUT / "tagged_v3_check.json")
    result = {}
    for org in ORGS:
        old, new = [r["scenarios"][org] for r in (prev, audit)]
        require(
            all(old[k] == new[k] for k in ("public_hash", "counts", "source")),
            "different comparison dataset",
        )
    for metric in ("day_index", "prior_outline"):
        before, after = [
            sum(r["scenarios"][o]["characters"][metric] for o in ORGS)
            for r in (prev, audit)
        ]
        result[metric] = dict(
            previous=before, current=after, relative_change=after / before - 1
        )
    return dict(
        provider_calls=audit["provider_calls"],
        sha256=file_hash(OUT / "context_v4_check.json"),
        prior_sha256=file_hash(OUT / "tagged_v3_check.json"),
        characters=result,
        paths={org: s["counts"] for org, s in audit["scenarios"].items()},
    )


def main():
    from .archive_review import review_archive
    from .archived_context import CODE, replay_context

    if code_hash() != CODE:
        # Newer protocols may verify the frozen report but must never rescore it.
        result = replay_context()
        print(
            json.dumps(
                dict(verified=result["count"], provider_calls=result["provider_calls"])
            )
        )
        return

    os.umask(0o077)
    configure()
    spec = read(BASE / "protocol.json")
    require(
        DATASET == "activity-actions-v3"
        and spec["protocol"] == PROTOCOL
        and spec["code"] == code_hash() == digest(spec["sources"])
        and spec["model"] == MODEL
        and spec["threshold"] == 0.5
        and spec["effort"] == "low",
        "wrong development protocol",
    )
    audit = read(OUT / "context_v4_check.json")
    dbs = {o: Corpus(o) for o in ORGS}
    try:
        check_audit(audit, dbs)
        pilot = historical(dbs)
    finally:
        for db in dbs.values():
            db.con.close()
    native, contrast = fixtures("native"), fixtures("contrast")
    n = sum(s["decisions"] for s in pilot["replay"].values()) + sum(
        s["verified"]["count"] for s in (native, contrast)
    )
    require(n == 54, "unexpected v4 sample size")
    report = dict(
        protocol=PROTOCOL,
        code=code_hash(),
        model=MODEL,
        effort="low",
        temperature=0,
        threshold=0.5,
        scope="development only. Historical, regenerated and label-free contrasts are separate.",
        attribution="Named detector alert plus the independent, evidence-checked Morpheus nomination. All known-source positives remain in the denominator.",
        audit=compare_audits(audit),
        historical=pilot,
        native=native,
        contrast=contrast,
        preview_comparison=visibility(),
        replayed_decisions=n,
        billing=costs(),
        archived_fixed_predictions=review_archive(),
    )
    sync(BASE / "summary.json", report)
    sync(BASE / "disclosure.json", asyncio.run(diagnose_disclosure()))
    print(
        json.dumps(
            dict(
                verified=n,
                tokens=report["billing"]["totals"],
                evidence=pilot["evidence"],
                preview=report["preview_comparison"],
            )
        )
    )
    print(BASE / "summary.json")


if __name__ == "__main__":
    main()
