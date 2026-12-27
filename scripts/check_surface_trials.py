"""Verify isolated arms against one unmodified company calendar, without a network."""

# ruff: noqa: E402
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from scripts.check_enterprise import audit, offline
from morpheus.enterprise.batch import publish
from morpheus.enterprise.history import ComponentHistory
from morpheus.enterprise.run import parser, prepare, simulate
from morpheus.enterprise.trials import (
    PROTOCOL,
    SURFACES,
    coverage,
    surface,
    trial_flags,
)


def verify_history(run):
    """Derive the private history from ordered public facts without reading the plan."""
    history, counts = ComponentHistory(), Counter()
    with (
        (run / "public/events.jsonl").open() as events,
        (run / "private/component_history.jsonl").open() as versions,
    ):
        for raw in events:
            e = json.loads(raw)
            if e["action"] != "publish":
                continue
            day = int(e["trace"]["trace_id"].split("T")[0][1:])
            row = history.observe(e, day)
            if row is None or row != json.loads(next(versions, "null")):
                raise ValueError(f"Edition history differs at {e['ref']}")
            counts[row["transition"]] += 1
        if next(versions, None) is not None:
            raise ValueError("Extra component versions")
    return counts


def verify_arm(run, control, group):
    trial = json.loads((run / "private/trial.json").read_text())
    manifest = json.loads((run / "manifest.json").read_text())
    keys = (
        "industry",
        "calendar_digest",
        "resource_digest",
        "entity_plan_digest",
        "person_days",
        "activities",
    )
    if (
        manifest["status"] != "completed"
        or manifest.get("portfolio_digest") != control.get("portfolio_digest")
        or manifest.get("schedule_version") != control.get("schedule_version")
        or trial["protocol"] != PROTOCOL
        or manifest["experiment_protocol"] != PROTOCOL
        or trial["surface"] != group
        or trial["sources"] != int(group != "control")
        or any(manifest[k] != control[k] for k in keys)
    ):
        raise ValueError("Calendar or trial identity mismatch")
    with (run / "private/placements.jsonl").open() as stream:
        placements = list(map(json.loads, stream))
    if len(placements) != trial["sources"]:
        raise ValueError("Wrong number of sources")
    evidence = None
    for p in placements:
        if surface(p["case"]) != group or any(
            p.get(k) != trial.get(k) for k in ("editor", "target", "case", "resource")
        ):
            raise ValueError("Unplanned source")
        if p["scheduled"]:
            evidence = p["trial_evidence"]
            if any(
                evidence["stages"][stage]["activities"] != len(set(p[stage]))
                for stage in ("exposed", "adopted", "executed", "realized")
            ):
                raise ValueError("Activity mismatch in isolated evidence")
            with (run / "private/labels.jsonl").open() as f:
                affected = {
                    (r["user"], r["day"]) for r in map(json.loads, f) if r["gold"]
                }
            realized = evidence["stages"]["realized"]
            if realized["employee_days"] != len(affected) or realized[
                "other_employee_days"
            ] != sum(u != p["editor"][0] for u, _ in affected):
                raise ValueError("Employee-day mismatch in isolated evidence")
    verified = audit(run)
    if group == "control" and verified["incident_days"]:
        raise ValueError("A control cannot have a linked outcome")
    counts = verify_history(run)
    if counts.total() != verified["integrity"]["publications"]:
        raise ValueError("Missing version history")
    return dict(
        status="verified",
        activities=manifest["activities"],
        days=manifest["person_days"],
        events=manifest["events"],
        sources=len(placements),
        scheduled=verified["published_or_delivered"],
        trial_evidence=evidence,
        transitions=counts,
        routine_publications=counts.total()
        - sum(bool(p.get("publication")) for p in placements),
        call_pairs=verified["integrity"]["call_pairs"],
        pool_digest=trial.get("pool_digest"),
    )


def check(schedules, scene, destination, schedule_mode="auto"):
    company = schedules / scene
    destination.mkdir(parents=True, exist_ok=False)
    options = [
        "--profile-dir",
        str(company / "generated_members"),
        "--schedule-dir",
        str(company / "init_schedule"),
        "--industry",
        scene,
        "--schedule-mode",
        schedule_mode,
        "--weeks",
        "1",
        "--agent-backend",
        "symbolic",
    ]
    parse = parser(True).parse_args
    frozen, baseline = simulate(
        parse([*options, "--output-dir", str(destination), "--plan-only"]), horizon=True
    )
    args = [*options, "--check-plan", str(frozen)]
    _, _, pool = prepare(parse([*args, "--cases", "100"]), True)
    report_coverage = coverage(pool)
    available = report_coverage["available"]
    groups = {}
    for group in ("control", *SURFACES):
        if group != "control" and not available[group]:
            groups[group] = dict(status="unavailable")
            continue
        with TemporaryDirectory(dir=destination) as tmp:
            config = parse([*args, "--output-dir", tmp, *trial_flags(group, None, 100)])
            run, _ = simulate(config, horizon=True)
            groups[group] = verify_arm(run, baseline, group)
            print(scene, group, "verified", flush=True)
    digests = {v["pool_digest"] for v in groups.values() if v.get("pool_digest")}
    if len(digests) != int(any(available.values())):
        raise ValueError("Source pool differs between arms")
    report = dict(
        scene=scene,
        schedule_version=baseline["schedule_version"],
        protocol=PROTOCOL,
        backend="offline_contract_only",
        plan=frozen.name,
        eligible=available,
        surface_coverage=report_coverage,
        groups=groups,
    )
    publish(destination / "summary.json", report)
    return report


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "--schedules", type=Path, default=ROOT.parent / "experiment_schedules"
    )
    cli.add_argument("--industry", choices=("internet", "finance", "ai"))
    cli.add_argument(
        "--schedule-mode", choices=("auto", "matrix", "coordinated"), default="auto"
    )
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args()
    os.umask(0o077)
    sys.addaudithook(offline)
    scenes = (args.industry,) if args.industry else ("internet", "finance", "ai")
    for scene in scenes:
        check(args.schedules, scene, args.out / scene, args.schedule_mode)


if __name__ == "__main__":
    main()
