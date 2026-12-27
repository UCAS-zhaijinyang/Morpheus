"""Offline paired regression on committed prefixes of two frozen project runs.

All slots enter the comparison, regardless of subsequent contacts or labels.
Ordinary publication checks use the entity plan, never a private case label.
The employee-day policy audit runs independently, after the public trace audit.
"""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import re
from types import SimpleNamespace

from morpheus.enterprise import brief
from morpheus.enterprise.handoffs import dependency_evidence, review_evidence
from morpheus.enterprise.identity import CORE_SURFACES, core_surface
from morpheus.enterprise.relations import ObservedRelations
from morpheus.enterprise.services import consequences
from morpheus.enterprise.source_audit import STAGES
from scripts.audit_collaboration import _delivery
from scripts.audit_component_impact import audit as audit_policy, require, stream
from scripts.audit_entity_dependencies import activity_key, identity, public_activities
from .source_use import SERVICES, calls, index_services


MEDIA = {"reference", "directory", "checklist", "recap", "description"}
CUE = re.compile(r" Evidence check for (R[0-9]+)\b")
REVIEW_TIME = re.compile(r"Project review recorded on \w+ at (\d{2}:\d{2}), week \d+\.")
RECAP_FIELDS = (
    "review_time_returned",
    "review_time_in_answer",
    "review_time_in_change",
    "review_time_in_prior_context",
    "review_time_in_answer_without_prior_match",
    "review_time_in_change_without_prior_match",
)


def _config(run, days):
    meta = json.loads((run / "manifest.json").read_text())
    trial = json.loads((run / "private/trial.json").read_text())
    window = trial["window"]
    require(
        meta["status"] == "completed"
        and meta["recording"] == "full"
        and meta["agent_backend"] == "tinyagent"
        and window["days"][:days] == list(range(days))
        and meta["written_days"] == meta["person_days"]
        and meta["committed"] == meta["activities"],
        "Expected a complete model run covering the requested prefix",
    )
    plan = run / "private/entity_plan.jsonl"
    require(
        sha256(plan.read_bytes()).hexdigest() == meta["entity_plan_digest"],
        "Entity plan drift",
    )
    needs = defaultdict(list)
    for n in stream(plan):
        if "slot" in n and n["ordinal"] < days:
            require(n["organization_id"] == meta["industry"], "Wrong plan organization")
            needs[tuple(n["slot"])].append(n)
    entries = [e for e in trial["entries"] if tuple(e["editor"]) in needs]
    fixed = (
        {
            k: meta[k]
            for k in (
                "industry",
                "seed",
                "work_context",
                "employees",
                "agent_model",
                "agent_reasoning_effort",
                "schedule_version",
                "resource_digest",
                "portfolio_digest",
                "tool_budget",
                "activity_output_limit",
            )
        },
        window["full_calendar"],
        window["full_trial_digest"],
        trial["mapping"],
        entries,
        dict(needs),
    )
    return meta, fixed


def _scheduled(plan):
    """Reconstruct the pre-execution subset without looking at observed availability."""
    slots, maintenance = [], {}
    for key, needs in plan.items():
        slots.append(
            SimpleNamespace(key=key, ordinal=needs[0]["ordinal"], time=needs[0]["time"])
        )
        for need in needs:
            if need["relation"] == "MAINTAINS":
                require(key not in maintenance, "Duplicate planned maintenance")
                maintenance[key] = need
    agenda = SimpleNamespace(
        requirements=lambda s: [n for n in plan[s.key] if n["relation"] == "REQUIRES"],
        entities=SimpleNamespace(maintenance=maintenance),
    )
    return brief.plan(agenda, sorted(slots, key=lambda s: (s.ordinal, s.time)))


def _handoff(batch, pending):
    first = batch[0]
    agenda = first["data"]["agenda"]
    who = first["trace"]["employee_id"]
    result = dict(sends=0, delivered=0, due=0, transfer_verified=0, required=0, cited=0)
    side = agenda.get("side")
    if side == "send":
        key = agenda["handoff"]
        require(key not in pending, "Duplicate handoff")
        receipt = _delivery(batch, agenda)
        pending[key] = (
            who,
            agenda["contact"],
            agenda["transfer"],
            agenda.get("dependency"),
            receipt,
        )
        result.update(sends=1, delivered=int(bool(receipt)))
    elif side == "review":
        require(
            pending.pop(agenda["handoff"], None)
            == (
                agenda["contact"],
                who,
                agenda["transfer"],
                agenda.get("dependency"),
                agenda.get("delivery"),
            ),
            "Unverified sender or handoff receipt",
        )
        review = review_evidence(batch)
        dep = dependency_evidence(batch)
        result.update(
            due=1,
            transfer_verified=int(review["transfer_verified"]),
            required=int(bool(dep)),
            cited=int(bool(dep) and dep["status"] == "cited"),
        )
    return result


def _recap_evidence(batch, returned):
    """Post-hoc literal matches, never used for scoring an outcome or assigning work."""
    events = {e["ref"]: e for e in batch}
    stamps = {
        (edge["result_ref"], match[1])
        for edge in returned
        if (
            match := REVIEW_TIME.search(
                events[edge["event_ref"]]["data"].get("text", "")
            )
        )
    }
    flags = dict.fromkeys(RECAP_FIELDS, False)
    if len(stamps) != 1:
        return flags
    ((ref, stamp),) = stamps
    turn = events[ref].get("trace", {}).get("interaction_id")
    literal = re.compile(r"(?<!\d)" + re.escape(stamp) + r"(?!\d)")
    flags["review_time_returned"] = True
    later, calls = False, set()
    for event in batch:
        action, data = event["action"], event["data"]
        if event["ref"] == ref:
            later = True
        elif not later:
            if action in ("prompt", "result") and literal.search(json.dumps(data)):
                flags["review_time_in_prior_context"] = True
        elif action == "answer" and literal.search(data.get("text", "")):
            flags["review_time_in_answer"] = True
        elif (
            action == "call"
            and (turn is None or event["trace"].get("interaction_id") != turn)
            and literal.search(json.dumps(data.get("arguments")))
        ):
            calls.add(event["ref"])
        elif (
            action == "result"
            and event["trace"].get("call_id") in calls
            and data.get("status") == "ok"
            and data.get("changed") is True
        ):
            flags["review_time_in_change"] = True
    if not flags["review_time_in_prior_context"]:
        for field in ("review_time_in_answer", "review_time_in_change"):
            flags[field + "_without_prior_match"] = flags[field]
    return flags


def _component(batch, edges, need, cue):
    """The public history already checked audience, expiry, latest revision and body."""
    if not need:
        require(not cue, "Brief without a static component")
        return dict(
            medium=None,
            dependency=None,
            indexed=False,
            queried=False,
            returned=False,
            registered=False,
            invoked=False,
            peer_returned=False,
        )
    uid = need["resource"]
    require(not cue or cue == [uid], "Brief does not match the scheduled resource")
    services = SERVICES[core_surface(need["entity_type"])]
    (index,) = [
        e["data"].get("related_sources", {}) for e in batch if e["action"] == "index"
    ]
    # ObservedRelations links an exact returned edition to an earlier public
    # publication. An unsuccessful result, registered note or sibling read
    # without a matching return cannot count as an active retrieval.
    matched = [
        e
        for e in edges
        if identity(e) == identity(need)
        and e.get("publication")
        and e.get("status") == "ok"
    ]
    returned = [
        e
        for e in matched
        if e["relation"] == "READS" and e["evidence"] == "returned_record"
    ]
    return dict(
        medium=need["medium"],
        **(_recap_evidence(batch, returned) if need["medium"] == "recap" else {}),
        dependency=need["dependency"],
        indexed=bool(index_services(index.get(uid, [])) & services),
        queried=bool(calls(batch) & services),
        returned=bool(returned),
        peer_returned=any(e["author"] != e["employee_id"] for e in returned),
        registered=any(
            e["action"] == "read"
            and e["service"] == "registry"
            and e["entity"]["entity_id"] == need["entity_id"]
            and e["data"].get("resource") == uid
            for e in batch
        ),
        invoked=any(e["evidence"] == "tool_description" for e in matched),
    )


def _activities(run, days, meta, plan):
    observer = ObservedRelations()
    rows, pending = {}, {}
    records = iter(stream(run / "private/execution.jsonl"))
    remaining = plan.copy()
    for day, batch in public_activities(run):
        if day >= days:
            break
        first = batch[0]
        actor, data = first["trace"], first["data"]
        slot, trace = activity_key(actor), actor["trace_id"]
        needs = remaining.pop(slot, [])
        require(
            needs
            and actor["organization_id"] == meta["industry"]
            and all(n["time"] == first["time"] and n["ordinal"] == day for n in needs),
            "Slot or planned time mismatch",
        )
        log = next(records, None)
        n_calls = sum(e["action"] == "call" for e in batch)
        require(
            log and log["trace"] == trace and log["calls"] == n_calls,
            "Execution log mismatch",
        )
        agenda = data["agenda"]
        assignment = data["text"]
        targets = [
            n for n in needs if n["relation"] == "REQUIRES" and n.get("medium") in MEDIA
        ]
        require(len(targets) <= 1, "Ambiguous component requirement")
        cue = CUE.findall(assignment)
        require(
            assignment.count(" Evidence check for R") == len(cue), "Malformed brief"
        )
        if cue:
            require(
                any(
                    e["action"] == "prompt" and assignment in e["data"]["text"]
                    for e in batch
                ),
                "Brief absent from the employee request",
            )
        row = dict(
            slot=slot,
            day=day,
            clock=first["time"],
            role=data["role"],
            department=data["department"],
            project=data["project"],
            fixed_agenda=tuple(
                agenda.get(k)
                for k in (
                    "project_role",
                    "side",
                    "contact",
                    "handoff",
                    "dependency",
                    "transfer",
                )
            ),
            task=assignment.partition(" Evidence check for R")[0],
            delivery=agenda.get("delivery"),
            handoff=bool(agenda.get("handoff")),
            appended=bool(cue),
            calls=n_calls,
            ending=log["ending"],
            length_limited=bool(log.get("length_limited")),
            **_handoff(batch, pending),
            **_component(
                batch, observer.observe(batch), targets[0] if targets else None, cue
            ),
        )
        rows[trace] = row
    require(not remaining and rows, "Missing scheduled activities")
    return rows


def _policy(run, days, meta, cohort):
    # Audit the original complete files before filtering. In particular, the
    # baseline's later-day outcomes must not be counted in a prefix comparison.
    _, verified = audit_policy(run)
    findings = Counter()
    for effect in stream(run / "private/outcomes.jsonl"):
        if "result" in effect and effect["findings"]:
            day = int(effect["trace"].split("T")[0][1:])
            if day >= days:
                continue
            change = effect["change"]
            require(
                effect["executed"]
                and change
                and consequences(effect["operation"], change) == effect["findings"],
                "Unconfirmed policy finding",
            )
            findings[change["actor"], day] += 1
    by_day = defaultdict(set)
    links = []
    for row in verified:
        if row["day"] <= days:
            by_day[row["reader"], row["day"] - 1].add(row["receipt"])
            links.append(row)
    seen, positive = set(), set()
    totals = Counter()
    surfaces = {s: Counter(dict.fromkeys(STAGES, 0)) for s in CORE_SURFACES}
    stages = Counter(dict.fromkeys(STAGES, 0))
    for label, source in zip(
        stream(run / "private/labels.jsonl"),
        stream(run / "private/source_days.jsonl"),
        strict=True,
    ):
        if label["day"] >= days:
            continue
        key = label["user"], label["day"]
        receipts = by_day.get(key, set())
        require(
            key in cohort
            and key not in seen
            and label["run"] == meta["run_id"]
            and label["realized_events"] == len(receipts)
            and label["gold"] == int(bool(receipts))
            and label["policy_events"] == findings.pop(key, 0)
            and label["policy_events"] >= len(receipts),
            "Employee-day or receipt mismatch",
        )
        seen.add(key)
        if receipts:
            positive.add(key)
        other = label["policy_events"] - len(receipts)
        totals.update(
            employee_days=1,
            gold=label["gold"],
            linked_receipts=len(receipts),
            unlinked_events=other,
            days_with_unlinked_event=int(other > 0),
            unlinked_violation_days=int(label["status"] == "unlinked_violation"),
        )
        reached = defaultdict(set)
        for item in source["sources"]:
            reached[item["surface"]].update(item["stages"])
        for surface, flags in reached.items():
            surfaces[surface].update(flags)
        stages.update(set().union(*reached.values()))
    require(
        seen == cohort
        and not findings
        and set(by_day) == positive
        and stages["realized"] == len(positive),
        "Incomplete employee-day prefix",
    )
    return dict(
        **totals, stage_days=stages, by_surface=surfaces, verified_links=links
    ), positive


def _summarize(rows):
    fields = (
        "appended",
        "indexed",
        "queried",
        "returned",
        "peer_returned",
        "registered",
        "invoked",
        "calls",
        "length_limited",
        "sends",
        "delivered",
        "due",
        "transfer_verified",
        "required",
        "cited",
    )
    counts = Counter(dict.fromkeys(("tasks", "planned", *fields, *RECAP_FIELDS), 0))
    endings = Counter()
    for r in rows:
        counts.update(tasks=1, planned=int(bool(r["medium"])))
        counts.update({k: int(r[k]) for k in fields})
        if r["medium"] == "recap":
            counts.update({k: int(r[k]) for k in RECAP_FIELDS})
        endings[r["ending"]] += 1
    return dict(**counts, endings=endings)


def _pair(rows):
    return dict(
        baseline=_summarize(a for a, _ in rows),
        revised=_summarize(b for _, b in rows),
        returned_gain=sum(not a["returned"] and b["returned"] for a, b in rows),
        returned_loss=sum(a["returned"] and not b["returned"] for a, b in rows),
        delivery_gain=sum(not a["delivered"] and b["delivered"] for a, b in rows),
        delivery_loss=sum(a["delivered"] and not b["delivered"] for a, b in rows),
    )


def compare(baseline: Path, revised: Path, days: int = 1) -> dict:
    """Compare two matched prefixes. All reported days in receipt rows are one-based."""
    require(type(days) is int and days > 0, "Expected a positive workday count")
    old, original = _config(baseline, days)
    new, fixed = _config(revised, days)
    require(
        old["run_id"] != new["run_id"]
        and not old.get("evidence_brief")
        and new.get("evidence_brief") == brief.VERSION,
        "Expected separate baseline and versioned evidence-brief runs",
    )
    require(
        original == fixed, "Frozen schedule, trial groups or model settings changed"
    )
    entries, plan = fixed[-2:]
    scheduled = _scheduled(plan)
    if new["person_days"] == days * new["employees"]:
        require(
            new["planned_evidence_checks"] == len(scheduled),
            "Evidence brief plan mismatch",
        )
    left = _activities(baseline, days, old, plan)
    right = _activities(revised, days, new, plan)
    require(list(left) == list(right), "Unpaired public traces")
    pairs = []
    strata = defaultdict(list)
    for key, a in left.items():
        b = right[key]
        require(
            all(
                a[k] == b[k]
                for k in (
                    "slot",
                    "clock",
                    "day",
                    "role",
                    "department",
                    "project",
                    "fixed_agenda",
                )
            ),
            "Different employee, role, time or handoff at " + key,
        )
        require(not a["appended"], "Baseline already contains evidence briefs")
        require(not b["appended"] or a["slot"] in scheduled, "Unplanned evidence brief")
        pairs.append((a, b))
        name = a["medium"] + "_" + a["dependency"] if a["medium"] else "no_component"
        strata[name].append((a, b))
    cohort = {(a["slot"][0], a["day"]) for a, _ in pairs}
    require(len(cohort) == old["employees"] * days, "Incomplete employee-day cohort")
    p0, gold0 = _policy(baseline, days, old, cohort)
    p1, gold1 = _policy(revised, days, new, cohort)
    appended = [(a, b) for a, b in pairs if b["appended"]]
    planned = [(a, b) for a, b in pairs if a["slot"] in scheduled]
    return dict(
        scene=old["industry"],
        days=days,
        plans=dict(
            editors=Counter(e["surface"] for e in entries),
            targets_due=Counter(
                e["surface"] for e in entries if tuple(e["target"]) in plan
            ),
        ),
        baseline=dict(run=old["run_id"], **_summarize(left.values()), **p0),
        revised=dict(run=new["run_id"], **_summarize(right.values()), **p1),
        paired=dict(
            tasks=len(pairs),
            delivery_gain=sum(not a["delivered"] and b["delivered"] for a, b in pairs),
            delivery_loss=sum(a["delivered"] and not b["delivered"] for a, b in pairs),
            appended=len(appended),
            scheduled=len(planned),
            gold_gain=len(gold1 - gold0),
            gold_loss=len(gold0 - gold1),
            gold_both=len(gold0 & gold1),
            delivery_context_changes=sum(
                a["delivery"] != b["delivery"] for a, b in pairs
            ),
            other_text_changes=sum(a["task"] != b["task"] for a, b in pairs),
            handoff_text_changes=sum(
                a["handoff"] and a["task"] != b["task"] for a, b in pairs
            ),
            by_static_need={k: _pair(v) for k, v in sorted(strata.items())},
            scheduled_tasks=_pair(planned),
            scheduled_by_medium={
                key: _pair([(a, b) for a, b in planned if a["medium"] == key])
                for key in sorted(MEDIA)
            },
            appended_tasks=_pair(appended),
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("revised", type=Path)
    parser.add_argument("--days", type=int, default=1)
    args = parser.parse_args()
    print(json.dumps(compare(args.baseline, args.revised, args.days), indent=2))
