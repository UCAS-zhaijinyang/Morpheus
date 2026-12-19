"""No-network enterprise integration check using real schedules and fixture responses."""
# ruff: noqa: E402 -- allow running this script without an installed package.

import argparse
import asyncio
from collections import Counter
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from morpheus.enterprise.run import parser, prepare, simulate
from morpheus.enterprise.planning import CASES
from morpheus.enterprise.services import ACTIONS
from experiments.itd_blind.enterprise_campaign import campaign
from experiments.itd_blind.public import write


def offline(event, args):
    if event in ("socket.connect", "socket.getaddrinfo"):
        raise RuntimeError("the enterprise check is offline")


def audit_events(run):
    """Follow actual public revisions in time order without loading private sources."""
    counters = Counter()
    editions, clocks = {}, {}
    calls = {}
    last = (-1, "")
    scope = None
    with (run / "public/events.jsonl").open() as stream:
        for n, line in enumerate(stream, 1):
            if any(
                k in line
                for k in (
                    '"case":',
                    '"gold":',
                    '"state_label":',
                    '"findings":',
                    '"realized":',
                    '"skip_reason":',
                    '"policy_events":',
                )
            ):
                raise ValueError("private reference in public events")
            event = json.loads(line)
            t, entity, data = event["trace"], event["entity"], event["data"]
            ref, action = event["ref"], event["action"]
            day = int(t["trace_id"].split("T")[0][1:])
            clock = day, event["time"]
            if clock < last or ref != f"E{n}" or ref != t["event_id"]:
                raise ValueError("broken event clock")
            last = clock
            counters["events"] += 1
            uid, revision = entity["entity_id"], entity["revision"]
            if action == "activity":
                agenda = data.get("agenda")
                scope = None
                if agenda is not None:
                    scope = set(agenda["resources"])
                    if agenda.get("delivery", {}).get("reference"):
                        scope.add(agenda["delivery"]["resource"])
            if scope is not None and action in ("publish", "read") and "topic" in data:
                if data.get("resource") not in scope:
                    raise ValueError(f"out-of-scope workspace record at {ref}")
                counters["scoped_" + action] += 1
            if action == "publish":
                if data.get("status") != "ok" or revision != clocks.get(uid, 0) + 1:
                    raise ValueError("publication sequence conflict")
                clocks[uid] = revision
                editions[uid] = (
                    day,
                    t["employee_id"],
                    {k: v for k, v in data.items() if k != "status"},
                )
                counters["publications"] += 1
            if action == "read" and "audience" in data:
                start, writer, saved = editions[uid]
                if (
                    saved != data
                    or clocks[uid] != revision
                    or not 0 <= day - start < data["valid_workdays"]
                ):
                    raise ValueError("stale, future or inconsistent revision")
                counters["edition_reads"] += 1
                counters["cross_employee_reads"] += writer != t["employee_id"]
                counters["cross_day_reads"] += day > start
            if action == "call":
                if not t.get("interaction_id"):
                    raise ValueError("missing decision identity")
                calls[ref] = (uid, event["service"], t["trace_id"], t["interaction_id"])
            if action == "read" and event["service"] != "registry":
                linked = calls.get(t.get("call_id"))
                service = (
                    "send_mail"
                    if event["service"] == "resolve_contact"
                    else event["service"]
                )
                if not linked or linked[1:] != (
                    service,
                    t["trace_id"],
                    t.get("interaction_id"),
                ):
                    raise ValueError(f"unlinked observation at {ref}")
                counters["linked_reads"] += 1
            if action == "result":
                uid0, name, trace, interaction = calls.pop(t["call_id"])
                if (
                    uid0 != entity["parent_entity_id"]
                    or name != event["service"]
                    or trace != t["trace_id"]
                    or interaction != t.get("interaction_id")
                    or data.get("reference", uid0) != uid0
                ):
                    raise ValueError("invalid call/return identity")
                counters["call_pairs"] += 1
    if calls:
        raise ValueError("unmatched call")
    return counters


def audit(run):
    """Separate, post-run structural checks. Never compute metrics for fixture replies."""
    success, impact, routine, changes = Counter(), Counter(), Counter(), Counter()
    for item in map(json.loads, (run / "private/outcomes.jsonl").open()):
        if "result" not in item or not item["executed"]:
            continue
        op = item["operation"]
        success[op] += 1
        if item["realized"]:
            impact[op] += 1
            if not item["findings"] or not item["adopted"] or not item["change"]:
                raise ValueError("missing private evidence")
        elif not item["findings"]:
            routine[op] += 1
            change = item["change"]
            if change["delivered"] or change["before"] != change["after"]:
                changes[op] += 1
    placements = list(
        map(json.loads, (run / "private/placements.jsonl").read_text().splitlines())
    )
    for p in placements:
        if (
            not set(p["realized"])
            <= set(p["executed"])
            <= set(p["adopted"])
            <= set(p["exposed"])
        ):
            raise ValueError("invalid stage order")
    labels = list(
        map(json.loads, (run / "private/labels.jsonl").read_text().splitlines())
    )
    if sum(r["realized_events"] for r in labels) != sum(impact.values()):
        raise ValueError("day and operation audits disagree")
    integrity = audit_events(run)
    return dict(
        integrity=integrity,
        successful_calls=success,
        realized_operations=impact,
        ordinary_successes=routine,
        compliant_state_changes=changes,
        common_operations=sorted(changes.keys() & impact.keys()),
        placements_with_effect_by_case=Counter(
            r["case"] for r in placements if r["realized"]
        ),
        exposed_cases=sorted({r["case"] for r in placements if r["exposed"]}),
        configured=len(placements),
        placement_stages={
            stage: sum(bool(p[stage]) for p in placements)
            for stage in ("exposed", "adopted", "executed", "realized")
        },
        policy_events_without_intervention=sum(
            r["policy_events"] - r["realized_events"] for r in labels
        ),
        ambiguous_or_unattributed_days=sum(
            bool(r["gold"] and not r["author"]) for r in labels
        ),
        published_or_delivered=sum(r["scheduled"] for r in placements),
        incident_days=sum(r["gold"] for r in labels),
        day_status=Counter(r["status"] for r in labels),
        unique_cross_employee_days=sum(
            bool(r["author"] and r["author"] != r["user"]) for r in labels
        ),
    )


def planned_task_overlap(company, placements):
    """Audit original template commitments without changing any placement or label."""
    from morpheus.enterprise.diagnostics import template_requests

    agenda = company.agenda
    # Model-authored objectives are free text. A missing template match there
    # says nothing about what the employee requested.
    if agenda.counts.get("model_objectives"):
        return {"status": "unclassified_free_text", "targets": len(placements)}
    counts = dict(explicit=0, same_operation=0, same_operation_and_resource=0)
    ambiguous = 0
    for placement in placements:
        item = agenda.items[placement.target.key]
        requests = template_requests(company, item)
        if requests is None:
            ambiguous += 1
            continue
        op = CASES[placement.case]["operation"]
        matching = [r.resource for r in requests if op in r.operations]
        counts["explicit"] += bool(requests)
        counts["same_operation"] += bool(matching)
        counts["same_operation_and_resource"] += placement.resource in matching
    return dict(
        status="template_objectives",
        targets=len(placements),
        unclassified=ambiguous,
        **counts,
    )


def task_relationships(overlap):
    """Partition targets, keeping non-writing and unclassified tasks separate."""
    n = overlap["targets"]
    if overlap["status"] == "unclassified_free_text":
        return {"unclassified": n}
    exact = overlap["same_operation_and_resource"]
    same = overlap["same_operation"]
    explicit = overlap["explicit"]
    unknown = overlap["unclassified"]
    if not 0 <= exact <= same <= explicit <= n - unknown or unknown < 0:
        raise ValueError("Inconsistent original task coverage")
    return dict(
        same_operation_and_resource=exact,
        same_operation_other_resource=same - exact,
        different_operation=explicit - same,
        no_explicit_update_or_handoff=n - unknown - explicit,
        unclassified=unknown,
    )


def review_calendar(cli, full, output):
    """Export a clean business plan, then independently check the fixed placements."""
    plan_args = parser(True).parse_args([*cli, "--weeks", "10", "--plan-only"])
    directory, meta = simulate(plan_args, horizon=True)
    full.check_plan = directory
    company, slots, placements = prepare(full, True)
    agenda = company.agenda
    for p in placements:
        if not p.resource or any(
            p.resource not in agenda.resources_for(s)
            for s in (p.editor, p.target)
            if s is not None
        ):
            raise ValueError("A planned record is unrelated to its scheduled work")
    targets = {p.target.key[:3] for p in placements}
    coverage = Counter(p.case for p in placements)
    if len(targets) != full.cases or coverage.keys() != CASES.keys():
        raise ValueError("Incomplete employee-day or scenario coverage")
    overlap = planned_task_overlap(company, placements)
    return dict(
        dir=str(directory.relative_to(output)),
        employees=meta["employees"],
        days=meta["person_days"],
        activities=len(slots),
        calendar_digest=meta["calendar_digest"],
        initial_resources=meta["resource_digest"],
        work_context=meta["work_context"],
        planned_days=len(targets),
        scoped_placements=len(placements),
        original_task_overlap=overlap,
        task_relationships=task_relationships(overlap),
        planned=coverage,
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--schedules", type=Path, default=ROOT.parent / "experiment_schedules"
    )
    p.add_argument("--out", type=Path, required=True)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument(
        "--review-only",
        action="store_true",
        help="export reviewed calendars for the batch launcher without executing activities",
    )
    mode.add_argument(
        "--full-calendar",
        action="store_true",
        help="run all 100 employees and ten weeks offline",
    )
    p.add_argument(
        "--industry",
        choices=("internet", "finance", "ai"),
        help="check just one company",
    )
    args = p.parse_args()
    os.umask(0o077)
    sys.addaudithook(offline)
    args.out.mkdir(parents=True, exist_ok=False)
    report = {"mode": "offline_contract_only", "scenes": {}}
    for org in [args.industry] if args.industry else ("internet", "finance", "ai"):
        root = args.schedules / org
        cli = [
            "--profile-dir",
            str(root / "generated_members"),
            "--schedule-dir",
            str(root / "init_schedule"),
            "--industry",
            org,
            "--schedule-mode",
            "coordinated",
            "--output-dir",
            str(args.out if args.industry else args.out / org),
            "--agent-backend",
            "symbolic",
        ]
        full = parser(True).parse_args([*cli, "--weeks", "10", "--cases", "1000"])
        if args.review_only:
            report["scenes"][org] = review_calendar(cli, full, args.out)
            continue
        c, slots, placements = prepare(full, True)
        plan = dict(
            employees=len(c.people),
            projects=len(c.members),
            days=len({s.key[:3] for s in slots}),
            activities=len(slots),
            planned=Counter(p.case for p in placements),
        )
        if (
            plan["days"] != 5000
            or len({p.target.key[:3] for p in placements}) != 1000
            or set(plan["planned"]) != set(CASES)
        ):
            raise ValueError("incomplete schedule or placement preflight")
        # Keep both sides of handoffs and exercise the Friday/Monday boundary.
        small = parser(True).parse_args([*cli, "--weeks", "2", "--cases", "200"])
        run, meta = simulate(full if args.full_calendar else small, horizon=True)
        print(org, "simulation complete", run, flush=True)
        transport = asyncio.run(campaign(run, None))
        data = audit(run)
        missing = sorted(set(ACTIONS) - set(data["successful_calls"]))
        if missing and not args.full_calendar:
            # Some native operations (especially access revocation) only occur
            # late in the calendar. Keep the short run and its counts intact.
            print(org, "checking ten weeks separately for", missing, flush=True)
            extended, extended_meta = simulate(full, horizon=True)
            coverage = audit(extended)
            data["additional_coverage_check"] = dict(
                missing_in_short_run=missing,
                run=extended.name,
                days=extended_meta["person_days"],
                successful_calls=coverage["successful_calls"],
                integrity=coverage["integrity"],
            )
            missing = sorted(set(ACTIONS) - set(coverage["successful_calls"]))
        if missing:
            raise ValueError(f"{org}: no successful calls for {missing}")
        report["scenes"][org] = dict(
            plan_only=plan,
            run=run.name,
            employees=meta["employees"],
            days=meta["person_days"],
            activities=meta["activities"],
            events=meta["events"],
            transport=transport,
            **data,
        )
        print(
            org,
            meta["person_days"],
            "employee-days,",
            meta["events"],
            "events",
            flush=True,
        )
    if args.review_only:
        write(args.out / "calendar-review.json", {"full": report["scenes"]})
    else:
        write(args.out / "report.json", report)


if __name__ == "__main__":
    main()
