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
from morpheus.enterprise.identity import identity
from morpheus.enterprise.planning import CASES
from morpheus.enterprise.services import ACTIONS
from morpheus.enterprise.relations import (
    assignment_resources,
    matches_lookup,
    returned_record,
)
from experiments.itd_blind.enterprise_campaign import campaign
from experiments.itd_blind.public import write
from scripts.audit_collaboration import PublicationHistory


def offline(event, args):
    if event in ("socket.connect", "socket.getaddrinfo"):
        raise RuntimeError("the enterprise check is offline")


def audit_events(run):
    """Follow actual public revisions in time order without loading private sources."""
    counters = Counter()
    editions = PublicationHistory()
    activity = None
    calls = {}
    requests, pending = {}, {}
    deleted = set()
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
            uid = entity["entity_id"]
            if action == "activity":
                activity = event
                scope = assignment_resources(data.get("agenda"))
            if scope is not None and action in ("publish", "read") and "topic" in data:
                if data.get("resource") in deleted:
                    raise ValueError(f"deleted workspace source at {ref}")
                if data.get("resource") in scope:
                    counters["scoped_" + action] += 1
                else:
                    # An explicit project query is read-only. No silent
                    # registration, unsolicited record or off-agenda edit.
                    call = t.get("call_id")
                    if action != "read" or not matches_lookup(
                        event["service"], requests.get(call), event, explicit=True
                    ):
                        raise ValueError(f"out-of-scope workspace record at {ref}")
                    pending.setdefault(call, []).append(event)
            if action in ("publish", "read"):
                edition = editions.observe(event, activity, day)
                if action == "publish":
                    counters["publications"] += 1
                elif edition:
                    counters["edition_reads"] += 1
                    counters["cross_employee_reads"] += (
                        edition.writer is not None
                        and edition.writer != t["employee_id"]
                    )
                    counters["cross_day_reads"] += day > edition.day
            if action == "call":
                if not t.get("interaction_id"):
                    raise ValueError("missing decision identity")
                calls[ref] = (uid, event["service"], t["trace_id"], t["interaction_id"])
                requests[ref] = data.get("arguments")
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
                requests.pop(t["call_id"])
                for read in pending.pop(t["call_id"], ()):
                    if not returned_record(read, data):
                        raise ValueError(f"missing project lookup result at {ref}")
                    counters["project_query_reads"] += 1
                if (
                    name == "delete_file"
                    and data.get("status") == "ok"
                    and data.get("changed")
                ):
                    deleted.add(data["resource"])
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


def _planned_dependency_pairs(company, slots):
    """Check temporal and material invariants on both ends of each required review."""
    from morpheus.domain.calendar import clock
    from morpheus.enterprise.handoffs import DEPENDENCIES

    pending, seen = {}, set()
    for slot in slots:
        item = company.agenda.items[slot.key]
        if not item.dependency:
            continue
        key = item.handoff
        if (
            item.dependency not in DEPENDENCIES
            or not key
            or item.transfer != "findings"
            or item.side not in ("send", "review")
        ):
            raise ValueError("Incomplete planned dependency")
        if item.side == "send":
            if key in seen or item.primary not in item.resources:
                raise ValueError("Repeated dependency or missing original source")
            seen.add(key)
            pending[key] = (slot, item)
            continue
        if key not in pending:
            raise ValueError("Dependent review precedes the producer")
        sender, source = pending.pop(key)
        if (
            source.contact != slot.user
            or item.contact != sender.user
            or sender.user == slot.user
            or item.dependency != source.dependency
            or not (
                slot.ordinal == sender.ordinal + 1
                or (
                    slot.ordinal == sender.ordinal
                    and clock(slot.time) - clock(sender.time) >= 40
                )
            )
        ):
            raise ValueError("Invalid dependency participants or time")
        asset = company.assets[source.primary]
        if item.dependency == "shared_record":
            if (
                source.primary != item.resources[0]
                or source.primary != source.resources[0]
                or not company.access(slot.user, asset).view
                or not company.describe(sender.user, asset).get("may_edit_file")
            ):
                raise ValueError("Dependent review lacks a common editable source")
        elif item.dependency == "shared_evidence":
            if (
                source.primary != item.primary
                or source.primary != item.resources[0]
                or any(
                    company.agenda.objectives[s.key].resources[0] != source.primary
                    or company.people[s.user]["project"] != asset.project
                    or not company.access(s.user, asset).view
                    for s in (sender, slot)
                )
            ):
                raise ValueError("Independent review lacks a common original source")
        elif (
            asset.classification == "restricted"
            or company.assets[source.resources[0]].classification != "internal"
            or company.people[slot.user]["department"]
            == company.people[sender.user]["department"]
        ):
            raise ValueError("Invalid cross-department dependency")
        yield sender, slot
    if pending or len(seen) != company.agenda.counts.get("dependencies", 0):
        raise ValueError("Unpaired planned dependency")


def planned_dependencies(company, slots):
    """Count the validated handoffs, independent of intervention scheduling."""
    from morpheus.enterprise.handoffs import DEPENDENCIES

    counts = Counter(dict.fromkeys(DEPENDENCIES, 0))
    for sender, reviewer in _planned_dependency_pairs(company, slots):
        counts[company.agenda.items[reviewer.key].dependency] += 1
        counts["cross_day"] += sender.ordinal != reviewer.ordinal
    required = sum(counts[key] for key in DEPENDENCIES)
    return dict(
        required=required,
        ordinary=company.agenda.counts["handoffs"] - required,
        **counts,
    )


def planned_handoff_overlap(company, slots, placements):
    """Join frozen activities by key. A shared subject alone is not a shared record.

    Count placements, never outcomes. ever_same_pair is an independent roster
    comparison. cross_day is the cross-day subset of same_send_slot.
    """
    roster = {}
    for slot in slots:
        if slot.key in roster:
            raise ValueError("Duplicate activity key in the frozen calendar")
        roster[slot.key] = slot
    senders = {
        review.key: sender
        for sender, review in _planned_dependency_pairs(company, roster.values())
    }
    employee_pairs = {(sender.user, key[0]) for key, sender in senders.items()}
    counts = dict(
        planned=0,
        cross_employee=0,
        ever_same_pair=0,
        required_review=0,
        same_sender=0,
        same_send_slot=0,
        same_primary=0,
        cross_day=0,
        same_primary_cross_day=0,
    )
    for p in placements:
        counts["planned"] += 1
        if p.editor is None or p.editor.user == p.target.user:
            continue
        editor, target = roster[p.editor.key], roster[p.target.key]
        if (editor.ordinal, editor.time) >= (target.ordinal, target.time):
            raise ValueError("Cross-employee editor must precede the target")
        counts["cross_employee"] += 1
        counts["ever_same_pair"] += (editor.user, target.user) in employee_pairs
        source = senders.get(target.key)
        if source is None:
            continue
        counts["required_review"] += 1
        if editor.user != source.user:
            continue
        counts["same_sender"] += 1
        if editor.key != source.key:
            continue
        counts["same_send_slot"] += 1
        cross_day = editor.ordinal != target.ordinal
        counts["cross_day"] += cross_day
        item = company.agenda.items[source.key]
        if (
            item.dependency in ("shared_record", "shared_evidence")
            and p.resource == item.primary
        ):
            counts["same_primary"] += 1
            counts["same_primary_cross_day"] += cross_day
    return counts


def planned_entity_overlap(company, placements):
    """Count identity agreement in an already frozen plan, never actual reads."""
    counts = dict(
        cross_employee=0,
        same_resource=0,
        same_resource_and_medium=0,
        same_entity=0,
        independent_same_editor_slot_and_resource=0,
        independent_same_editor_slot_and_entity=0,
    )
    for p in placements:
        if not p.editor or p.editor.user == p.target.user:
            continue
        counts["cross_employee"] += 1
        if not p.resource:
            continue
        case = CASES[p.case]
        medium = case["medium"]
        uid = identity(company, p.target.user, medium, case["operation"], p.resource)
        records = [
            n
            for n in company.agenda.requirements(p.target)
            if n.get("medium") and n["resource"] == p.resource
        ]
        same = [n for n in records if n["medium"] == medium]
        exact = [n for n in same if n["entity_id"] == uid]
        counts["same_resource"] += bool(records)
        counts["same_resource_and_medium"] += bool(same)
        counts["same_entity"] += bool(exact)
        counts["independent_same_editor_slot_and_resource"] += any(
            n.get("review_of") == p.editor.key for n in records
        )
        counts["independent_same_editor_slot_and_entity"] += any(
            n.get("review_of") == p.editor.key for n in exact
        )
    return counts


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
    handoffs = planned_handoff_overlap(company, slots, placements)
    paired = [p for p in placements if p.handoff]
    if not (
        handoffs["required_review"] == handoffs["same_primary"] == len(paired)
        and all(
            p.handoff
            == agenda.items[p.target.key].handoff
            == agenda.items[p.editor.key].handoff
            for p in paired
        )
    ):
        raise ValueError("Automatic review placement does not match the frozen handoff")
    # Keep experiment metadata out of the clean calendar and public traces.
    private = output / "private"
    private.mkdir(mode=0o700, exist_ok=True)
    with (private / f"{company.industry}-pairs.jsonl").open("x") as stream:
        for p in paired:
            row = dict(
                handoff=p.handoff,
                editor=p.editor.key,
                target=p.target.key,
                primary=p.resource,
                case=p.case,
                dependency=agenda.items[p.target.key].dependency,
            )
            stream.write(json.dumps(row, sort_keys=True) + "\n")
    return dict(
        dir=str(directory.relative_to(output)),
        employees=meta["employees"],
        days=meta["person_days"],
        activities=len(slots),
        calendar_digest=meta["calendar_digest"],
        initial_resources=meta["resource_digest"],
        entity_plan_digest=meta["entity_plan_digest"],
        entity_dependencies=dict(
            scheduled_maintenance=len(agenda.entities.maintenance),
            independent_review_comparisons=len(agenda.entities.comparisons),
            requirements=Counter(
                need["dependency"]
                for slot in slots
                for need in agenda.requirements(slot)
            ),
        ),
        work_context=meta["work_context"],
        planned_days=len(targets),
        scoped_placements=len(placements),
        dependencies=planned_dependencies(company, slots),
        handoff_overlap=handoffs,
        planned_entity_overlap=planned_entity_overlap(company, placements),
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
