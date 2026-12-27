"""Trace actual interactions first, then compare with the frozen business plan."""

# ruff: noqa: E402
import argparse
from collections import Counter, defaultdict
from contextlib import nullcontext
import gzip
from hashlib import sha256
from itertools import groupby
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]
from morpheus.enterprise.relations import ObservedRelations, assignment_resources
from scripts.audit_collaboration import PublicationHistory


def lines(path):
    stream = path.open() if path.exists() else gzip.open(str(path) + ".gz", "rt")
    with stream:
        yield from map(json.loads, stream)


def require(condition, error):
    if not condition:
        raise ValueError(error)


def identity(row):
    return row["entity_type"], row["entity_id"], row["resource"]


def matches(need, edge):
    if identity(need) != identity(edge) or edge.get("status", "ok") != "ok":
        return False
    if need["entity_type"] in ("tool", "tool_function"):
        return edge["relation"] == "INVOKES"
    return edge["relation"] == "READS"


def activity_key(row):
    return row["employee_id"], row["week"], row["date"], row["schedule_index"]


def component_counts():
    return Counter(
        planned=0,
        observed=0,
        cross_employee=0,
        from_planned_maintenance=0,
        neither_activity_has_handoff=0,
        cross_day=0,
    )


class RevisionAudit:
    """Track changes of subject using consecutive, committed editions only."""

    def __init__(self):
        self.last = {}
        self.changed = set()
        self.used = set()
        self.counts = Counter(
            publications=0,
            revisions=0,
            different_topic=0,
            different_audience=0,
            cross_employee_uses=0,
            distinct_versions_used=0,
        )

    def observe(self, batch, edges):
        for event in batch:
            if event["action"] != "publish":
                continue
            entity, data = event["entity"], event["data"]
            uid = entity["entity_type"], entity["entity_id"]
            version = entity["revision"]
            scope = data.get("audience_type"), data["audience"]
            previous = self.last.get(uid)
            require(
                data["status"] == "ok"
                and version == (previous[0] + 1 if previous else 1),
                "Broken entity revision sequence",
            )
            self.counts["publications"] += 1
            if previous:
                require(
                    previous[1] == data["resource"], "Record changed business object"
                )
                self.counts["revisions"] += 1
                self.counts["different_audience"] += previous[3] != scope
                if previous[2] != data["topic"]:
                    self.counts["different_topic"] += 1
                    self.changed.add(event["ref"])
            self.last[uid] = version, data["resource"], data["topic"], scope

        # One use per version per activity. No credit for a registry listing,
        # an attempted query, or a read of another audience's earlier edition.
        used = {
            e["publication"]
            for e in edges
            if e["relation"] in ("READS", "INVOKES")
            and e["publication"] in self.changed
            and e["author"]
            and e["author"] != e["employee_id"]
        }
        self.counts["cross_employee_uses"] += len(used)
        self.used.update(used)
        self.counts["distinct_versions_used"] = len(self.used)


def verified_source(published, edge):
    source = published.get(edge["publication"])
    require(source is not None, "Missing prior edit")
    edit = source[0]
    require(
        identity(edit) == identity(edge)
        and edit["employee_id"] == edge["author"]
        and edit["revision"] == edge["revision"]
        and edit["trace_id"] == edge["source_trace"]
        and int(edit["event_ref"][1:]) < int(edge["event_ref"][1:]),
        "Mismatched source",
    )
    return source


class ObservedUse:
    """Count a returned edition and a successful service use separately.

    No plan match is required. Within one activity each publication counts
    once per channel, including when a lookup was repeated.
    """

    def __init__(self, evidence=None, *, with_plan=True):
        self.evidence = evidence
        self.with_plan = with_plan
        self.counts = {
            key: Counter(
                total=0,
                cross_day=0,
                outside_assignment=0,
            )
            for key in ("returns", "invocations")
        }
        if self.with_plan:
            for row in self.counts.values():
                row.update(listed=0, unlisted=0, unlisted_other_day=0)
        self.by_type = defaultdict(Counter)
        self.days = defaultdict(set)

    def observe(self, edges, published, needs, context, day):
        planned = {identity(n) for n in needs} if self.with_plan else None
        assigned = assignment_resources(context)
        seen = set()
        records = []
        for edge in edges:
            if not edge["author"] or edge["author"] == edge["employee_id"]:
                continue
            if edge["relation"] == "READS" and edge["evidence"] == "returned_record":
                channel = "returns"
            elif edge["relation"] == "INVOKES" and edge["evidence"] in (
                "tool_description",
                "contact_resolution",
            ):
                channel = "invocations"
            else:
                continue
            edit, prior_day, _, _ = verified_source(published, edge)
            ref = edge["publication"]
            read, call, result = (
                int(edge[k][1:]) for k in ("read_ref", "call_ref", "result_ref")
            )
            require(
                edit["evidence"] == "publication"
                and edge["status"] == "ok"
                and prior_day <= day
                and int(ref[1:]) < read < result
                and (
                    read < call < result
                    if edge["evidence"] == "tool_description"
                    else call < read
                ),
                "Invalid publication, read or dispatch order",
            )
            if (channel, ref) in seen:
                continue
            seen.add((channel, ref))
            listed = identity(edge) in planned if planned is not None else None
            outside = edge["resource"] not in assigned
            row = self.counts[channel]
            row["total"] += 1
            if listed is not None:
                row["listed" if listed else "unlisted"] += 1
                row["unlisted_other_day"] += not listed and prior_day < day
            row["cross_day"] += prior_day < day
            row["outside_assignment"] += outside
            self.by_type[channel][edge["entity_type"]] += 1
            person_day = (edge["employee_id"], day)
            self.days[channel, "all"].add(person_day)
            if listed is False:
                self.days[channel, "unlisted"].add(person_day)
            if outside:
                self.days[channel, "outside"].add(person_day)
            record = dict(
                **edge,
                ordinal=day,
                source_ordinal=prior_day,
                **({"listed": listed} if self.with_plan else {}),
                outside_assignment=outside,
            )
            records.append(record)
            if self.evidence is not None:
                self.evidence.write(json.dumps(record, ensure_ascii=False) + "\n")
        return records

    def report(self):
        return {
            key: dict(
                counts,
                by_type=dict(self.by_type[key]),
                employee_days=len(self.days[key, "all"]),
                **(
                    {"days_with_unlisted": len(self.days[key, "unlisted"])}
                    if self.with_plan
                    else {}
                ),
                days_outside_assignment=len(self.days[key, "outside"]),
            )
            for key, counts in self.counts.items()
        }


def public_activities(run):
    """Read only the ordered public stream, including the actual version history."""
    history = PublicationHistory()
    previous = (-1, "")
    industry = None
    seen = set()
    count = 0
    deleted = set()
    events = lines(run / "public/events.jsonl")
    for trace, rows in groupby(events, lambda e: e["trace"]["trace_id"]):
        batch = list(rows)
        first = batch[0]
        actor = first["trace"]
        key = activity_key(actor)
        day = int(trace.split("T")[0][1:])
        industry = industry or actor["organization_id"]
        require(
            first["action"] == "activity"
            and trace not in seen
            and "agenda" in first["data"]
            and (day, first["time"]) >= previous,
            "Expected ordered coordinated public activities",
        )
        seen.add(trace)
        previous = day, first["time"]
        scope = assignment_resources(first["data"]["agenda"])
        for event in batch:
            count += 1
            clock = event["trace"]
            require(
                event["ref"] == clock["event_id"] == f"E{count}"
                and activity_key(clock) == key
                and clock["organization_id"] == industry
                and clock["sim_time"] == event["time"] == first["time"],
                "Inconsistent public event order or actor at " + trace,
            )
            data = event["data"]
            if event["action"] in ("read", "publish"):
                edition = history.observe(event, first, day)
                if edition:
                    require(data["resource"] not in deleted, "Deleted workspace source")
                    if event["action"] == "publish" or event["service"] in (
                        "registry",
                        "resolve_contact",
                    ):
                        require(
                            data["resource"] in scope,
                            "Unexpected workspace publication or dispatch",
                        )
            elif (
                event["action"] == "result"
                and event["service"] == "delete_file"
                and data.get("status") == "ok"
                and data.get("changed")
            ):
                deleted.add(data["resource"])
        yield day, batch
    require(count > 0, "No public activities")


def audit_public(run, *, observed_evidence=None, on_activity=None):
    """Reconstruct actual employee links without a manifest, private plan or labels."""
    observer = ObservedRelations()
    observed = ObservedUse(observed_evidence, with_plan=False)
    published, days = {}, set()
    summary = Counter()
    for day, batch in public_activities(run):
        first = batch[0]
        days.add((first["trace"]["employee_id"], day))
        summary["activities"] += 1
        summary["events"] += len(batch)
        edges = observer.observe(batch)
        for edge in edges:
            if edge["relation"] == "EDITS" and edge["evidence"] == "publication":
                published[edge["event_ref"]] = (edge, day, None, None)
        uses = observed.observe(edges, published, None, first["data"]["agenda"], day)
        if on_activity is not None:
            on_activity(day, batch, uses)
    summary["employee_days"] = len(days)
    return dict(
        mode="public_only", summary=summary, observed_cross_employee=observed.report()
    )


def read_plan(rows, industry):
    """Check who may maintain each record. Only publications identify actual writers."""
    roster, scheduled, requirements = {}, {}, defaultdict(list)
    for row in rows:
        require(row["organization_id"] == industry, "Wrong plan organization")
        if row.get("scope") == "roster":
            editors = row.get("maintainers", [row["employee_id"]])
            require(
                row["relation"] == "MAINTAINS"
                and identity(row) not in roster
                and isinstance(editors, list)
                and editors
                and editors[0] == row["employee_id"]
                and all(isinstance(user, str) and user for user in editors)
                and len(set(editors)) == len(editors),
                "Duplicate or invalid responsibility",
            )
            roster[identity(row)] = editors
            continue
        key = tuple(row["slot"])
        require(key[0] == row["employee_id"], "Plan employee mismatch")
        if row.get("scope") == "scheduled":
            require(
                row["relation"] == "MAINTAINS"
                and key not in scheduled
                and key[0] in roster.get(identity(row), ()),
                "Invalid maintenance slot",
            )
            scheduled[key] = row
        else:
            require(
                row["relation"] == "REQUIRES"
                and row.get("maintainer") == roster.get(identity(row), (None,))[0],
                "Invalid requirement",
            )
            requirements[key].append(row)
    return roster, scheduled, requirements


def audit(run, *, evidence=None, observed_evidence=None):
    """Use one company clock. A matching author requires the exact earlier edition."""
    meta = json.loads((run / "manifest.json").read_text())
    require(
        meta["status"] == "completed"
        and meta["recording"] == "full"
        and meta.get("schedule_mode") in ("coordinated", "matrix"),
        "Expected a completed coordinated or matrix full run",
    )
    plan = run / "private/entity_plan.jsonl"
    require(
        sha256(plan.read_bytes()).hexdigest() == meta["entity_plan_digest"],
        "Entity plan changed",
    )
    roster, scheduled, requirements = read_plan(lines(plan), meta["industry"])

    observer = ObservedRelations()
    observed = ObservedUse(observed_evidence)
    revisions = RevisionAudit()
    stored = lines(run / "private/entity_events.jsonl")
    summary, relations, by_mode = Counter(), Counter(), defaultdict(Counter)
    components = defaultdict(component_counts)
    comparisons = Counter(
        planned=0,
        source_published=0,
        correct_review_read=0,
        both_review_and_current_read=0,
        different_resource_versions=0,
    )
    duties, missed = {}, Counter()
    planned_editors, published_editors = defaultdict(set), defaultdict(set)
    published, people, days, linked_days = {}, set(), set(), set()
    for day, batch in public_activities(run):
        first = batch[0]
        t = first["trace"]
        trace, user = t["trace_id"], t["employee_id"]
        key = activity_key(t)
        needs = requirements.pop(key, [])
        require(
            needs and t["organization_id"] == meta["industry"], "Unexpected activity"
        )
        require(
            all(n["time"] == first["time"] and n["ordinal"] == day for n in needs),
            "Activity clock differs from plan",
        )
        people.add(user)
        days.add((user, day))
        context = first["data"].get("agenda", {})
        handoff = context.get("handoff")
        duty = scheduled.pop(key, None)
        if duty:
            require(
                duty["ordinal"] == day
                and duty["time"] == first["time"]
                and any(
                    n["dependency"] == "necessary"
                    and n["entity_type"] == "resource"
                    and n["resource"] == duty["resource"]
                    for n in needs
                ),
                "Maintenance differs from its primary assignment",
            )
            summary["scheduled_maintenance"] += 1
            planned_editors[identity(duty)].add(user)
            duties[key] = (duty, handoff, None)
        edges = observer.observe(batch)
        revisions.observe(batch, edges)
        summary["activities"] += 1
        summary["events"] += len(batch)
        for edge in edges:
            require(
                next(stored, None) == edge,
                "Observed relations differ from public events at " + trace,
            )
            relations[edge["relation"]] += 1
            if edge["relation"] == "EDITS":
                planned = bool(
                    duty
                    and identity(duty) == identity(edge)
                    and duty["employee_id"] == user
                    and any(
                        event["ref"] == edge["event_ref"]
                        and event["action"] == "publish"
                        and event["data"].get("topic") == duty["operation"]
                        for event in batch
                    )
                )
                if planned:
                    summary["maintenance_published"] += 1
                    published_editors[identity(duty)].add(user)
                    duties[key] = (duty, handoff, edge["event_ref"])
                    duty = None
                published[edge["event_ref"]] = (edge, day, handoff, planned)
        if duty:
            summary["maintenance_missing"] += 1
            if any(
                x["original"] == duty["resource"]
                for x in context.get("working_copies", ())
            ):
                missed["replaced"] += 1
            elif duty["resource"] not in context.get("resources", ()):
                missed["not_in_live_scope"] += 1
            else:
                missed["in_scope_without_publication"] += 1
        observed.observe(edges, published, needs, context, day)
        # One use per planned dependency and activity. Repeated calls add no credit.
        for need in needs:
            mode = by_mode[need["dependency"]]
            mode["planned"] += 1
            is_component = "medium" in need
            if is_component:
                component = components[need["entity_type"]]
                component["planned"] += 1
            review = need.get("review_of")
            if review:
                origin = duties.get(tuple(review))
                require(
                    origin
                    and identity(origin[0]) == identity(need)
                    and origin[0]["employee_id"] != user
                    and origin[0]["ordinal"] < day
                    and not origin[1]
                    and not handoff
                    and need["dependency"] == "necessary"
                    and need.get("medium") == "recap",
                    "Unverified independent review",
                )
                comparisons["planned"] += 1
                comparisons["source_published"] += int(origin[2] is not None)
            edge = next((item for item in edges if matches(need, item)), None)
            if not edge:
                continue
            mode["observed"] += 1
            if is_component:
                component["observed"] += 1
            if not edge["author"] or edge["author"] == user:
                continue
            _, prior_day, meeting, maintained = verified_source(published, edge)
            mode["cross_employee"] += 1
            if not is_component:
                continue
            component["cross_employee"] += 1
            if not maintained:
                continue
            component["from_planned_maintenance"] += 1
            mode["from_planned_maintenance"] += 1
            correct_review = bool(review and edge["publication"] == origin[2])
            current = None
            if correct_review:
                comparisons["correct_review_read"] += 1
                current = next(
                    (
                        e
                        for e in edges
                        if e["relation"] == "READS"
                        and e["entity_type"] == "resource"
                        and e["entity_id"] == need["resource"]
                        and e["evidence"] == "live_read"
                    ),
                    None,
                )
                if current:
                    comparisons["both_review_and_current_read"] += 1
                    comparisons["different_resource_versions"] += int(
                        current["revision"] != edge["resource_revision"]
                    )
            independent = not meeting and not handoff
            if independent:
                component["neither_activity_has_handoff"] += 1
                linked_days.add((user, day))
            if prior_day < day:
                component["cross_day"] += 1
            if evidence is not None:
                evidence.write(
                    json.dumps(
                        dict(
                            **edge,
                            source_ordinal=prior_day,
                            ordinal=day,
                            neither_activity_has_handoff=independent,
                            dependency=need["dependency"],
                            matched_scheduled_review=correct_review,
                            current_read_ref=current["event_ref"] if current else None,
                        ),
                        ensure_ascii=False,
                    )
                    + "\n"
                )
    require(
        not requirements
        and not scheduled
        and next(stored, None) is None
        and len(people) == meta["employees"]
        and len(days) == meta["person_days"]
        and summary["events"] == meta["events"]
        and comparisons["planned"]
        == meta.get("planning", {}).get("independent_review_comparisons", 0)
        and summary["activities"] == meta["activities"],
        "Incomplete run or trailing records",
    )
    summary.update(
        employee_days=len(days),
        independent_component_user_days=len(linked_days),
        roster_records=len(roster),
        shared_roster_records=sum(len(editors) > 1 for editors in roster.values()),
        scheduled_multi_editor_records=sum(
            len(v) > 1 for v in planned_editors.values()
        ),
        published_multi_editor_records=sum(
            len(v) > 1 for v in published_editors.values()
        ),
    )
    totals = component_counts()
    for counts in components.values():
        totals.update(counts)
    return dict(
        industry=meta["industry"],
        backend=meta["agent_backend"],
        work_context=meta["work_context"],
        summary=summary,
        relations=relations,
        observed_cross_employee=observed.report(),
        by_dependency=dict(by_mode),
        components=dict(components),
        component_totals=totals,
        independent_reviews=comparisons,
        workspace_revisions=revisions.counts,
        missing_maintenance=missed,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument(
        "--evidence",
        type=Path,
        help="Write matching planned-maintenance reads and invocations to a new file",
    )
    parser.add_argument(
        "--observed-evidence",
        type=Path,
        help="Write all verified cross-employee component returns and invocations, including unplanned ones",
    )
    parser.add_argument(
        "--public-only",
        action="store_true",
        help="Read only public/events.jsonl[.gz]. Omit all plan comparisons and private data.",
    )
    args = parser.parse_args()
    if args.public_only and args.evidence:
        parser.error(
            "--evidence compares against a plan. Use --observed-evidence with --public-only."
        )
    with (
        args.evidence.open("x") if args.evidence else nullcontext() as target,
        (
            args.observed_evidence.open("x")
            if args.observed_evidence
            else nullcontext()
        ) as observed,
    ):
        if args.public_only:
            report = audit_public(args.run, observed_evidence=observed)
        else:
            report = audit(args.run, evidence=target, observed_evidence=observed)
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
