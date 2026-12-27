"""Freeze clean matrix calendars and optionally exercise all days without a model."""

# ruff: noqa: E402
import argparse
from collections import Counter
import csv
import gzip
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import re
import shutil
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from contextlib import nullcontext

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from morpheus.enterprise.project_trials import project_coverage, project_plan
from morpheus.enterprise.run import parser, prepare, simulate
from morpheus.enterprise.services import INDUSTRIES
from morpheus.enterprise.trials import coverage as surface_counts
from scripts.audit_collaboration import audit as audit_handoffs
from scripts.matrix_fixture import HandoffFixture
from scripts.audit_entity_dependencies import audit as audit_entities
from scripts.check_enterprise import offline, planned_dependencies
from scripts.export_interaction_subset import export_subset


def material_coverage(plan):
    """Check initial evidence only. A populated record need not answer a task."""
    gaps = Counter()
    missing = set()
    readable = 0
    for asset in json.loads((plan / "resources.json").read_text()):
        if asset["kind"] not in ("file", "report", "article", "table"):
            continue
        readable += 1
        text = asset["content"].strip()
        reason = None
        if not text:
            reason = "empty"
        elif text == asset["title"] or re.fullmatch(
            r"[^\n]+ / [PX]\d+ / edition \d+", text
        ):
            reason = "heading_only"
        elif asset["kind"] == "table":
            try:
                rows = csv.reader(StringIO(text), strict=True)
                header = next(rows)
                if (
                    len(header) < 2
                    or not all(field.strip() for field in header)
                    or len(set(header)) != len(header)
                    or not any(len(row) == len(header) and any(row) for row in rows)
                ):
                    reason = "no_tabular_sample"
            except (csv.Error, StopIteration):
                reason = "no_tabular_sample"
        if reason:
            gaps[reason] += 1
            missing.add(asset["id"])
    any_gap = only_gaps = 0
    with (plan / "agenda.jsonl").open() as stream:
        for row in map(json.loads, stream):
            refs = set(row["resources"])
            any_gap += bool(refs & missing)
            only_gaps += bool(refs) and refs <= missing
    return dict(
        readable=readable,
        missing=len(missing),
        reasons=dict(gaps),
        activities_with_gap=any_gap,
        activities_only_gaps=only_gaps,
    )


def verify_day_file(run, meta):
    seen, follow_ups, missing = set(), set(), {}
    for line in (run / "public/person_agent_day.jsonl").open():
        row = json.loads(line)
        key = row["user"], row["day"]
        if key in seen or not 2 <= len(row["tasks"]) <= 6:
            raise ValueError("Invalid employee-day")
        seen.add(key)
        for task in row["tasks"]:
            first = task["events"][0]["data"]
            context = first["agenda"]
            if context.get("side") == "review" and not context.get("delivery"):
                missing[context["handoff"]] = (*key, first["project"])
            if previous := context.get("follow_up"):
                handoff = previous["handoff"]
                if not (previous["day"] < row["day"] and handoff not in follow_ups):
                    raise ValueError("Non-causal or duplicate follow-up")
                if previous["status"] == "missing_delivery" and missing.get(
                    handoff
                ) != (row["user"], previous["day"], first["project"]):
                    raise ValueError("Missing review has no matching upstream evidence")
                follow_ups.add(handoff)
    if len(seen) != meta["person_days"]:
        raise ValueError("Incomplete day export")
    return dict(
        employee_days=len(seen),
        missing_deliveries=len(missing),
        follow_ups=len(follow_ups),
    )


def planned_entity_coverage(plan, selected):
    """Compare the observed index to the frozen roster only after day selection."""
    with plan.open() as stream:
        planned = {
            (row["entity_type"], row["entity_id"], row["resource"])
            for row in map(json.loads, stream)
            if row.get("scope") == "roster" and row.get("medium")
        }
    with gzip.open(selected) as stream:
        observed = {
            (row["entity_type"], row["entity_id"], row["resource"])
            for row in map(json.loads, stream)
        }
    return dict(
        planned=len(planned),
        observed=len(planned & observed),
        outside_plan=len(observed - planned),
        coverage=len(planned & observed) / len(planned) if planned else None,
    )


def keep_interactions(run, directory):
    """Retain both public sources so every selected observation can be replayed."""
    archive = directory / "source"
    public = archive / "public"
    public.mkdir(mode=0o700, parents=True, exist_ok=False)
    for name in ("events.jsonl", "person_agent_day.jsonl"):
        with (
            (run / "public" / name).open("rb") as src,
            gzip.open(public / (name + ".gz"), "xb", compresslevel=1) as dst,
        ):
            shutil.copyfileobj(src, dst)
    shutil.copyfile(run / "manifest.json", archive / "manifest.json")
    return export_subset(archive, directory / "interactions", compress=True)


def check(schedules, out, org, weeks, execute, *, coverage=False, interactions=False):
    path = schedules / org
    cli = [
        "--industry",
        org,
        "--schedule-mode",
        "matrix",
        "--weeks",
        str(weeks),
        "--profile-dir",
        str(path / "generated_members"),
        "--schedule-dir",
        str(path / "init_schedule"),
        "--output-dir",
        str(out / org),
        "--agent-backend",
        "symbolic",
    ]
    plan, meta = simulate(parser(True).parse_args([*cli, "--plan-only"]), horizon=True)
    args = parser(True).parse_args(
        [*cli, "--check-plan", str(plan), "--trial-surface", "control"]
    )
    company, slots, placements = prepare(args, True)
    days = Counter(s.key[:3] for s in slots)
    projects = company.portfolio["projects"]
    employees = company.portfolio["employees"]
    if (
        placements
        or len(days) != 500 * weeks
        or len(employees) != 100
        or min(days.values()) < 2
        or max(days.values()) > 6
        or any(not 1 <= len(p["projects"]) <= 3 for p in employees.values())
    ):
        raise ValueError("Unexpected project or calendar coverage")
    access_checks = 0
    for pid, project in projects.items():
        for user in employees:
            for uid in project["resources"]:
                if company.access(user, company.assets[uid]).view != (
                    user in project["members"]
                ):
                    raise ValueError("Initial workspace access differs from membership")
                access_checks += 1
    planning = meta["planning"]
    report = dict(
        dir=str(plan.relative_to(out)),
        employees=len(employees),
        days=len(days),
        activities=len(slots),
        work_context=meta["work_context"],
        schedule_version=meta["schedule_version"],
        calendar_digest=meta["calendar_digest"],
        initial_resources=meta["resource_digest"],
        entity_plan_digest=meta["entity_plan_digest"],
        portfolio_digest=meta["portfolio_digest"],
        cross_department_projects=len(projects),
        initial_access_checks=access_checks,
        employees_on_multiple_projects=sum(
            len(p["projects"]) > 1 for p in employees.values()
        ),
        daily_workload=Counter(days.values()),
        dependencies=planned_dependencies(company, slots),
        entity_inventory=company.agenda.entities.inventory,
        initial_materials=material_coverage(plan),
        cross_department_handoffs=planning.get("cross_department_handoffs", 0),
    )
    if coverage:
        # Inspect an independent copy of the frozen plan. No candidate enters
        # the control run, and unavailable surfaces stay in the denominator.
        audit_args = parser(True).parse_args(
            [*cli, "--check-plan", str(plan), "--cases", str(100 * weeks)]
        )
        audit_company, _, candidates = prepare(audit_args, True)
        report["surface_coverage"] = surface_counts(candidates)
        if audit_company.matrix_version == "matrix-v2":
            _, trial = project_plan(audit_company, audit_args, candidates)
            report["project_coverage"] = project_coverage(trial)
    if execute:
        # Keep the frozen plan and audit totals. The fixture event streams can
        # take gigabytes, so materialize just one company at a time.
        with TemporaryDirectory(dir=out) as temp:
            args.output_dir = Path(temp)
            fixture = (
                patch("morpheus.enterprise.tools.OfflineModel", HandoffFixture)
                if execute == "handoffs"
                else nullcontext()
            )
            with fixture:
                run, result = simulate(args, horizon=True)
            if (
                result["status"] != "completed"
                or result["calendar_digest"] != meta["calendar_digest"]
            ):
                raise ValueError("Execution and reviewed agenda differ")
            with (run / "public/events.jsonl").open() as stream:
                collaboration = audit_handoffs(map(json.loads, stream))
            if collaboration["handoffs"] != planning.get("handoffs", 0):
                raise ValueError("Execution omitted a handoff")
            changes = list(
                map(
                    json.loads,
                    (run / "private/document_history.jsonl").read_text().splitlines(),
                )
            )
            if execute == "handoffs" and (
                collaboration.get("dependencies", {}).get("cited", 0)
                != report["dependencies"]["required"]
                or len(changes) != report["dependencies"]["shared_record"]
            ):
                raise ValueError("Missing test delivery, revision or review")
            report["symbolic"] = dict(
                fixture=execute,
                **verify_day_file(run, result),
                events=result["events"],
                collaboration=collaboration,
                entities=audit_entities(run)["summary"],
                document_changes=len(changes),
                multi_author_documents=len(
                    {
                        row["resource"]
                        for row in changes
                        if len(row["active_authors"]) > 1
                    }
                ),
                manifest_sha256=sha256(
                    (run / "manifest.json").read_bytes()
                ).hexdigest(),
            )
            if interactions:
                report["interaction_subset"] = keep_interactions(run, out / org)
                report["entity_coverage"] = planned_entity_coverage(
                    plan / "entity_plan.jsonl",
                    out / org / "interactions/entities.jsonl.gz",
                )
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--schedules", type=Path, default=ROOT.parent / "experiment_schedules"
    )
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--weeks", type=int, choices=range(1, 11), default=10)
    p.add_argument(
        "--execute",
        choices=("symbolic", "handoffs"),
        help="audit a generic symbolic actor or the scripted handoff client",
    )
    p.add_argument("--industry", choices=INDUSTRIES)
    p.add_argument(
        "--export-interactions",
        action="store_true",
        help="retain compressed public logs and export verified cross-employee reader-days",
    )
    p.add_argument(
        "--coverage",
        action="store_true",
        help="report both raw and project-filtered surface counts without applying them",
    )
    args = p.parse_args()
    if args.export_interactions and not args.execute:
        p.error("--export-interactions requires --execute")
    sys.addaudithook(offline)
    args.out.mkdir(mode=0o700, parents=True, exist_ok=False)
    records = {}
    for org in [args.industry] if args.industry else INDUSTRIES:
        report = check(
            args.schedules,
            args.out,
            org,
            args.weeks,
            args.execute,
            coverage=args.coverage,
            interactions=args.export_interactions,
        )
        records[org] = report
        (args.out / org / "audit.json").write_text(json.dumps(report, indent=2) + "\n")
        print(
            org,
            report["days"],
            "employee-days",
            report["activities"],
            "activities",
            flush=True,
        )
    (args.out / "calendar-review.json").write_text(
        json.dumps({"mode": "offline_matrix_control", "full": records}, indent=2) + "\n"
    )


if __name__ == "__main__":
    main()
