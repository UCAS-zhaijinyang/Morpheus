"""Reproduce the peer-v5 development results offline, with source scoring for Morpheus only."""

import asyncio
from collections import Counter
from contextlib import ExitStack
import csv
import json

from .acceptance import read, require
from .archive_review import REFERENCES, _settings
from .archived_peer import CODE, audit_inputs
from .archived_context import BASE as OLD, PILOT, replay_context
from .dataset import BUNDLE, DATASET
from .joint_report import summarize
from .peer import PROTOCOL, PeerInvestigation
from .peer_fixtures import CASE_IDS, FOLDER
from .peer_trial import BASE, LIMIT, MODEL, ROOT, collect, inputs, plan
from .pipeline import pipeline_counts
from .public import METHODS, ORGS, digest, file_hash
from .run import Replay, decide
from .score import truth
from .smoke_report import billing, load_rows, positive_read
from .validate_tagged import allowance


async def paired_decisions(items, archived):
    """Replay MOLE on current public inputs, requiring exact equality at every turn."""
    current = await collect(items, False, 1)
    clients = {org: Replay(PILOT / org, MODEL) for org in ORGS}
    native = Replay(OLD / "native", MODEL)
    pairs = {}
    for (case, (db, w)), record in zip(items.items(), current, strict=True):
        require(record["case"] == case and record["view"] == digest(w), "wrong case")
        if case in CASE_IDS:
            identity = dict(case=case)
            group, client = "native", native
        else:
            identity = dict(org=db.org, user=w[-1]["user"], day=w[-1]["day"])
            group, client = "historical", clients[db.org]
        baseline = {}
        for m in METHODS:
            old = archived[group][(*identity.values(), m)]
            require(old["view"] == record["view"], "different focal observations")
            if m != "morpheus":
                replayed = await decide(client, db, w, m, protocol=PROTOCOL)
                require(
                    digest(dict(**identity, method=m, view=digest(w), **replayed))
                    == digest(old),
                    f"changed MOLE capture: {case}/{m}",
                )
            baseline[m] = old
        pairs[case] = (baseline, dict(baseline, morpheus=record))
    return pairs


def references(items):
    """Never consult labels for selection, request construction or a replay decision."""
    labels = FOLDER / "sealed/labels.csv"
    require(
        file_hash(labels)
        == read(FOLDER / "manifest.json")["labels_sha256"]
        == read(OLD / "cases/manifest.json")["labels_sha256"],
        "changed control labels",
    )
    result = {}
    with labels.open(newline="") as stream:
        for row in csv.DictReader(stream):
            case = row["case"]
            require(
                case in CASE_IDS and case not in result, "duplicate or unknown case"
            )
            day = items[case][1][-1]
            require(
                (day["user"], day["day"]) == (row["user"], int(row["day"])),
                "unmatched control",
            )
            result[case] = dict(gold=int(row["gold"]), author=row["author"] or None)
    paths = {
        org: BUNDLE / org / "person_day_dataset/person_day_labels.csv" for org in ORGS
    }
    require(
        digest({o: file_hash(p) for o, p in paths.items()}) == REFERENCES,
        "changed historical labels",
    )
    for org, path in paths.items():
        with path.open(newline="") as stream:
            by_key = {row["person_day_id"]: row for row in csv.DictReader(stream)}
        require(len(by_key) == 5000, "incomplete historical labels")
        for case, (db, w) in items.items():
            if case in CASE_IDS or db.org != org:
                continue
            user, day = w[-1]["user"], w[-1]["day"]
            (key,) = db.con.execute(
                "SELECT key FROM days WHERE user=? AND day=?", (user, day)
            ).fetchone()
            row = by_key[key]
            require(
                (row["employee_id"], row["source_run_id"]) == (user, db.meta["run"]),
                "unmatched historical reference",
            )
            result[case] = dict(key=key, **truth(row))
    require(set(result) == set(items), "incomplete references")
    return result


def disclosed(item, result, ref):
    """Audit disclosure after scoring. Report no credit for seeing the correct employee."""
    db, w = item
    inv = PeerInvestigation(db, w)
    peer = result["review"]["peers"]
    shown = {tuple(k) for k in peer["shown"]}
    require(
        inv.previewed <= shown <= inv.links.keys()
        and len(inv.links) == peer["linked"]
        and digest(inv.preview) == peer["preview_digest"],
        "inconsistent disclosure",
    )
    details = dict(
        linked=peer["linked"],
        previewed=peer["previewed"],
        shown=len(shown),
        tools=dict(Counter(c["query"]["tool"] for c in peer["tools"])),
        partial_peer_queries=sum(bool(c["unread"]) for c in peer["tools"]),
        proposals=[c["disposition"] for c in result["source_checks"]],
    )
    author = ref["author"]
    if not author or author == w[-1]["user"]:
        return details
    if "key" in ref:
        target = positive_read(
            db, dict(key=ref["key"], user=w[-1]["user"], day=w[-1]["day"])
        )
    else:
        # These fixed two-person controls contain exactly one read linked to a direct edit.
        (target,) = {r for r, _ in inv.links}
    relevant = {
        k for k, e in inv.links.items() if k[0] == target and e["editor"] == author
    }
    context_queries, task_queries = [], []
    for entry in peer["tools"]:
        q = entry["query"]
        if q["ref"] != target:
            continue
        if q["tool"] == "get_edit_context" and (target, q["edit"]) in relevant:
            context_queries.append(entry)
        if q["tool"] == "get_peer_task" and q["employee"] == author:
            task_queries.append(entry)
    details["reference_check"] = dict(
        read=target,
        read_cited=target in result["citations"],
        distinct_earlier_editors=len(
            {e["editor"] for k, e in inv.links.items() if k[0] == target}
        ),
        writer_linked=bool(relevant),
        writer_task_shown=bool(relevant & shown),
        completed_edit_contexts=sum(not e["unread"] for e in context_queries),
        completed_writer_tasks=sum(not e["unread"] for e in task_queries),
        partial_writer_tasks=sum(bool(e["unread"]) for e in task_queries),
        history_queried=any(
            c["query"] == dict(tool="get_version_history", ref=target)
            for c in result["review"]["coverage"]
        ),
    )
    return details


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
        case = row["case"]
        row["previous_morpheus_score"] = old["scores"]["morpheus"]
        row["previous_morpheus_nominated"] = old["nominated"]
        row["morpheus_evidence"] = disclosed(
            items[case], pairs[case][1]["morpheus"], refs[case]
        )
    current["previous_morpheus"] = before["methods"]["morpheus"]
    return current


def build():
    require(DATASET == "activity-actions-v3", "wrong development dataset")
    archived = replay_context()
    with _settings(), ExitStack() as stack:
        items = inputs(stack)
        require(read(ROOT / "plan.json") == plan(items), "changed trial")
        require((ROOT / "verified.json").is_file(), "unverified trial")
        audit = audit_inputs(items)
        pairs = asyncio.run(paired_decisions(items, archived))
        cost = billing(ROOT)
        limit = allowance(ROOT, LIMIT, 0, False)
        require(
            cost["tokens"] + cost["estimated_reserve"] <= limit, "allowance exceeded"
        )
        refs = references(items)
        historical = [c for c in items if c not in CASE_IDS]
        require(len(historical) == 6 and len(pairs) == 14, "unexpected cohort")
        report = dict(
            protocol=PROTOCOL,
            code=CODE,
            model=MODEL,
            effort="low",
            temperature=0,
            threshold=0.5,
            scope="Development only. Historical and stub-generated controls are separate.",
            attribution="Morpheus only. Joint top-k uses all known-source positives, including missed incidents and abstentions.",
            audit=audit,
            verified=read(ROOT / "verified.json"),
            offline_mole_decisions=2 * len(pairs),
            report_provider_calls=0,
            initial_limit=LIMIT,
            cumulative_limit=limit,
            billing=cost,
            historical=cohort_summary(historical, items, pairs, refs),
            native=cohort_summary(CASE_IDS, items, pairs, refs),
        )
        require(report == read(BASE / "summary.json"), "changed v5 summary")
        return report


def historical_writers(report):
    """Post-hoc ambiguity in the final edit tables of these three historical examples."""
    decisions = {d["case"]: d for d in read(ROOT / "predictions.json")}
    turns = {r["hash"]: r["input"] for r in load_rows(ROOT / "responses.jsonl")}
    rows = {}
    for row in report["historical"]["rows"]:
        check = row["morpheus_evidence"].get("reference_check")
        if not check:
            continue
        case, target = row["case"], check["read"]
        last = turns[decisions[case]["queries"][-1][1]]
        table = last["today"]["edit_table"]
        # positive_read() verifies the same service and applied value in this pilot.
        entries = (
            dict(zip(table["columns"], values, strict=True)) for values in table["rows"]
        )
        editors = {
            item["editor"]
            for item in entries
            if target in item["reads"]
            and item["component"] == "tool_result"
            and item["field_if_returned"] == "value"
            and item["value_if_returned"] == "reviewed"
        }
        rows[case] = dict(
            read=target,
            distinct_earlier_editors=check["distinct_earlier_editors"],
            displayed_same_value_editors=len(editors),
            reference_writer_included=row["author"] in editors,
        )
    return dict(
        scope="Post-scoring diagnostic for the three reviewed-status pilots only. Counts are not predictions.",
        provider_calls=0,
        input_hashes=report["verified"]["hashes"],
        rows=rows,
    )


def main():
    report = build()
    require(
        historical_writers(report) == read(BASE / "editor_ambiguity.json"),
        "changed v5 diagnostic",
    )
    print(
        json.dumps(
            {k: report[k]["methods"] for k in ("historical", "native")}, indent=2
        )
    )
    print(BASE / "summary.json")


if __name__ == "__main__":
    main()
