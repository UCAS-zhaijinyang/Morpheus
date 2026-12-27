"""Offline project study from frozen calendars. Never request model responses."""

# ruff: noqa: E402
import argparse
from collections import Counter, defaultdict
import gzip
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from morpheus.enterprise.batch import publish
from morpheus.enterprise.run import parser, simulate
from morpheus.enterprise.checkpoint import fingerprint
from morpheus.enterprise.project_trials import PROJECT_PROTOCOL, project_coverage
from scripts.audit_project_calendar import audit as calendar_audit
from scripts.check_enterprise import audit, offline


def audit_days(run, trial):
    """Cross-check private contacts without deriving any contact from membership."""
    private = run / "private"
    counts = Counter(none=0, single=0, multiple=0)
    by_surface = Counter()
    seen = set()
    cross_project = set()
    multi_surface = multi_activities = multi_results = 0
    with (private / "placements.jsonl").open() as f:
        placements = list(map(json.loads, f))
    if len(placements) != trial["sources"]:
        raise ValueError("Incomplete project placements")
    published = {
        row.get("publication") or row["trace"]: row
        for row in placements
        if row["scheduled"]
    }
    observed = {k: set() for k in published}
    if len(published) != sum(r["scheduled"] for r in placements):
        raise ValueError("Ambiguous project source")
    with (
        (private / "source_days.jsonl").open() as records,
        (private / "labels.jsonl").open() as labels,
        (run / "public/person_agent_day.jsonl").open() as days,
    ):
        for lines in zip(records, labels, days, strict=True):
            row, label, day = map(json.loads, lines)
            key = row["user"], row["day"]
            n = len(row["sources"])
            surfaces = sorted({s["surface"] for s in row["sources"]})
            group = ("none", "single", "multiple")[min(n, 2)]
            if (
                key in seen
                or key != (day["user"], day["day"])
                or key != (label["user"], label["day"])
                or row["run"] != label["run"]
                or row["contact_class"] != group
                or row["source_count"] != n
                or row["surfaces"] != surfaces
                or row["surface_count"] != len(surfaces)
                or n != len({s["source_id"] for s in row["sources"]})
                or row["stages"]["exposed"] != n
                or bool(row["stages"]["realized"]) != bool(label["gold"])
            ):
                raise ValueError("Inconsistent employee-day audit")
            seen.add(key)
            counts[group] += 1
            multi_surface += row["surface_count"] > 1
            by_surface.update(row["surfaces"])
            if not n:
                continue
            events = {e["ref"]: e for task in day["tasks"] for e in task["events"]}
            # Different projects on the same day need not share a decision.
            trace_groups, result_groups = defaultdict(set), defaultdict(set)
            for s in row["sources"]:
                uid = s["source_id"]
                p = published.get(uid)
                if not p or (
                    s["source_project"] != p["trial_evidence"]["project"]
                    or s["surface"] != trial["mapping"][s["source_project"]]
                    or s["case"] != p["case"]
                    or s["resource"] != p["resource"]
                    or s["author"] != p["editor"][0]
                ):
                    raise ValueError("Project source identity mismatch")
                for contact in s["contacts"]:
                    event = events[contact["read"]]
                    trace = contact["trace"]
                    if (
                        event["trace"]["trace_id"] != trace
                        or event["entity"]["entity_id"] != s["entity_id"]
                        or event["entity"]["revision"] != s["revision"]
                        or trace not in p["exposed"]
                        or any(
                            events[ref]["action"] != "result"
                            or events[ref]["trace"]["trace_id"] != trace
                            for ref in contact["results"]
                        )
                    ):
                        raise ValueError("Missing committed evidence")
                    observed[uid].add(trace)
                    trace_groups[trace].add(s["surface"])
                    for ref in contact["results"]:
                        result_groups[ref].add(s["surface"])
                    if (
                        contact["reader_project"]
                        and contact["reader_project"] != s["source_project"]
                    ):
                        cross_project.add(key)
            multi_activities += sum(len(g) > 1 for g in trace_groups.values())
            multi_results += sum(len(g) > 1 for g in result_groups.values())
    if any(observed[k] != set(p["exposed"]) for k, p in published.items()):
        raise ValueError("Contact and placement logs disagree")
    return dict(
        employee_days=len(seen),
        contact_days=counts,
        multi_surface_days=multi_surface,
        multi_surface_activities=multi_activities,
        multi_surface_results=multi_results,
        committed_by_surface=Counter(
            p["trial_evidence"]["surface"] for p in published.values()
        ),
        observed_sources_by_surface=Counter(
            p["trial_evidence"]["surface"] for k, p in published.items() if observed[k]
        ),
        skipped_reasons=Counter(
            p["skip_reason"] for p in placements if not p["scheduled"]
        ),
        cross_project_contact_days=len(cross_project),
        by_surface=by_surface,
    )


def check(schedules, plan, out, pool_size, *, reviewed=None, archive=True):
    meta = json.loads((plan / "manifest.json").read_text())
    org = meta["industry"]
    source = schedules / org
    grouping = calendar_audit(plan)
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    publish(out / "calendar.json", grouping)
    with TemporaryDirectory(dir=out) as temp:
        args = parser(True).parse_args(
            [
                "--industry",
                org,
                "--schedule-mode",
                "matrix",
                "--weeks",
                "10",
                "--profile-dir",
                str(source / "generated_members"),
                "--schedule-dir",
                str(source / "init_schedule"),
                "--check-plan",
                str(plan),
                "--output-dir",
                temp,
                "--agent-backend",
                "symbolic",
                "--project-groups",
                "--cases",
                str(pool_size),
            ]
        )
        run, result = simulate(args, horizon=True)
        trial = json.loads((run / "private/trial.json").read_text())
        if (
            trial["protocol"] != PROJECT_PROTOCOL
            or {p: g for p, g in trial["mapping"].items() if p.startswith("X")}
            != grouping["mapping"]
            or (reviewed is not None and project_coverage(trial) != reviewed)
            or trial["sources"] + sum(trial["excluded"].values()) != pool_size
            or sum(trial["by_surface"].values()) != trial["sources"]
            or any(
                result[k] != meta[k]
                for k in (
                    "calendar_digest",
                    "resource_digest",
                    "entity_plan_digest",
                    "portfolio_digest",
                    "person_days",
                    "activities",
                )
            )
            or result["person_days"] != 5000
            or result["status"] != "completed"
        ):
            raise ValueError("Unexpected project trial or plan drift")
        summary = audit_days(run, trial)
        integrity = audit(run)
        if (
            summary["employee_days"] != result["person_days"]
            or integrity["configured"] != trial["sources"]
        ):
            raise ValueError("Project exercise is incomplete")
        # Retain source logs in the same public/private split. Never use the
        # deterministic actor's action choices as live model measurements.
        for folder, names in (
            ("public", ["events", "person_agent_day"]),
            (
                "private",
                [
                    "placements",
                    "outcomes",
                    "labels",
                    "source_days",
                    "component_history",
                ],
            ),
        ):
            dest = out / folder
            if not archive and folder == "public":
                continue
            dest.mkdir(mode=0o700)
            for name in names if archive else ():
                with (
                    (run / folder / (name + ".jsonl")).open("rb") as src,
                    gzip.open(
                        dest / (name + ".jsonl.gz"), "xb", compresslevel=1
                    ) as dst,
                ):
                    shutil.copyfileobj(src, dst)
        shutil.copyfile(run / "private/trial.json", out / "private/trial.json")
        shutil.copyfile(run / "manifest.json", out / "manifest.json")
        report = dict(
            industry=org,
            mode="offline_project_check",
            trial_digest=fingerprint(trial),
            shared_calendar=grouping["summary"],
            planned_by_surface=trial["by_surface"],
            first_two_days=trial["first_two_days"],
            empty_projects=trial["empty_projects"],
            archived_logs=archive,
            source_counts=trial["by_project"],
            unavailable=trial["unavailable"],
            excluded=trial["excluded"],
            source_pool=trial["pool_size"],
            planned=trial["sources"],
            committed=integrity["published_or_delivered"],
            events=integrity["integrity"]["events"],
            **summary,
        )
        publish(out / "summary.json", report)
        return report


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--review", type=Path, required=True)
    cli.add_argument("--schedules", type=Path, required=True)
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument(
        "--summary-only",
        action="store_true",
        help="retain the trial, manifest and audits but discard symbolic event streams",
    )
    args = cli.parse_args()
    sys.addaudithook(offline)
    args.out.mkdir(mode=0o700, parents=True, exist_ok=False)
    plans = json.loads((args.review / "calendar-review.json").read_text())["full"]
    data = {}
    for org in ("internet", "finance", "ai"):
        data[org] = check(
            args.schedules,
            args.review / plans[org]["dir"],
            args.out / org,
            1000,
            reviewed=plans[org].get("project_coverage"),
            archive=not args.summary_only,
        )
        print(org, data[org], flush=True)
    publish(args.out / "summary.json", data)


if __name__ == "__main__":
    main()
