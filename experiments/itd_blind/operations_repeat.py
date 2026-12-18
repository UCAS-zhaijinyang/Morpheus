"""One preregistered calendar replication with unchanged schedules and decision rules.

This script has no model-service option. Its output is separate from both the
original verification and any future real-model release. It never searches seeds.
"""

from __future__ import annotations
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import sys

from .operations_blind import observations
from .operations_experiment import measure, source_digest
from .operations_generate import BASE, PROTOCOL, generator_digest, offline
from .operations_release import _build
from .operations_review import review_day
from .operations_view import event_date
from .public import ORGS, ROOT, compact, digest, file_hash, write

OUT = BASE / "replication-01"
PREFIX = "department-operations-v3/replication-01/"


def _seed(slot):
    return int(hashlib.sha256((PREFIX + slot).encode()).hexdigest()[:7], 16)


def plan():
    return dict(
        purpose="Second service calendar with fixed published rules. Same people and placements.",
        seeds_from="First seven SHA256 digits: " + PREFIX + "{operations,routine}",
        operations_seed=_seed("operations"),
        change_seed=_seed("routine"),
        script=file_hash(Path(__file__)),
        generator=generator_digest(),
        detector=source_digest(),
        verification=file_hash(BASE / "verification/local-01/frozen.json"),
        metrics_per_organization=PROTOCOL["metrics_per_organization"],
        inputs={
            o: json.loads((BASE / "verification" / o / "inputs.json").read_text())[
                "original_digest"
            ]
            for o in ORGS
        },
    )


def verify_sources(root):
    frozen = json.loads((BASE / "verification/local-01/frozen.json").read_text())
    spec = plan()
    if (
        spec["generator"] != frozen["generator"]
        or spec["detector"] != frozen["code"]
        or json.loads((root / "plan.json").read_text()) != spec
    ):
        raise ValueError("replication protocol or frozen code changed")
    return spec


def generate(root, org):
    from morpheus.cli import context
    from morpheus.simulation.walk import build_parser, run_schedules

    spec = verify_sources(root)
    folder = root / org
    folder.mkdir()
    schedule = ROOT / "experiment_schedules" / org
    manifest = schedule / "scenario_manifest.json"
    source = json.loads(manifest.read_text())
    context.company_id = source["company_id"]
    context.work_days = tuple(source["work_days"])
    os.environ["MORPHEUS_FILE_ROOT"] = str(folder / "employee-files")
    profiles = schedule / "generated_members"
    original = schedule / "init_schedule"
    positions = schedule / "threat_placements.jsonl"
    sources = [
        *profiles.glob("*.jsonc"),
        *original.glob("week_*/*.json"),
        *(schedule / "team").glob("*.json"),
        manifest,
        positions,
    ]
    if (
        digest({str(p.relative_to(schedule)): file_hash(p) for p in sources})
        != spec["inputs"][org]
    ):
        raise ValueError("changed original population, schedule or placement")
    args = build_parser(horizon=True).parse_args(
        [
            "--profile-dir",
            str(profiles),
            "--schedule-dir",
            str(original),
            "--output-dir",
            str(folder),
            "--weeks",
            "10",
            "--workers",
            "2",
            "--agent-backend",
            "tinyagent",
            "--placement-file",
            str(positions),
            "--operations",
            "--business-changes",
            "--change-seed",
            str(spec["change_seed"]),
            "--operations-seed",
            str(spec["operations_seed"]),
        ]
    )
    run, meta = run_schedules(args, horizon=True)
    verify_sources(root)
    if (
        meta["status"] != "completed"
        or meta["agent_backend"] != "tinyagent_stub"
        or meta["placements"] != 1000
    ):
        raise ValueError("unexpected generator backend or incomplete replication")
    print(org, run.name, meta["events"], flush=True)


def predict(release, org, output=None):
    sha = hashlib.sha256()
    n = 0
    for window, index in observations(release, org):
        d = window[-1]
        row = (
            compact(dict(org=org, view=digest(d), **review_day(index, d))).encode()
            + b"\n"
        )
        sha.update(row)
        if output is not None:
            output.write(row)
        n += 1
    if n != 5000:
        raise ValueError("incomplete replication")
    return sha.hexdigest()


def verify(root):
    spec = verify_sources(root)
    runs = {}
    source = {}
    for org in ORGS:
        (run,) = (root / org).glob("run_*")
        m = json.loads((run / "manifest.json").read_text())
        if (
            m["operations"]["seed"] != spec["operations_seed"]
            or m["change_seed"] != spec["change_seed"]
            or m["person_day_dataset"]["complete_person_days"] != 5000
            or m["status"] != "completed"
            or m["placements"] != 1000
        ):
            raise ValueError("replication inputs changed")
        runs[org], source[org] = run, m
    release = root / "public"
    if not release.exists():
        _build(release, runs, source, fixture=True)
    manifest = json.loads((release / "release.json").read_text())
    if manifest["fixture"] is not True or any(
        manifest["scenes"][o]["run"] != runs[o].name
        or manifest["scenes"][o]["source"]
        != file_hash(runs[o] / "person_day_dataset/person_day.jsonl")
        for o in ORGS
    ):
        raise ValueError("foreign public data")
    seal = dict(
        plan=digest(spec), release=file_hash(release / "release.json"), predictions={}
    )
    target = root / "predictions"
    target.mkdir(exist_ok=True)
    for org in ORGS:
        path = target / f"{org}.jsonl"
        if not path.exists():
            with path.with_suffix(".part").open("wb") as f:
                predict(release, org, f)
            f_path = path.with_suffix(".part")
            f_path.replace(path)
        seal["predictions"][org] = file_hash(path)
        print("frozen", org, flush=True)
    frozen = root / "frozen.json"
    if frozen.exists() and json.loads(frozen.read_text()) != seal:
        raise ValueError("frozen replication changed")
    if not frozen.exists():
        write(frozen, seal)
    for org in ORGS:
        if predict(release, org) != seal["predictions"][org]:
            raise ValueError("detached replication failed")
        print("replayed", org, flush=True)
    verify_sources(root)
    write(root / "replayed.json", seal)
    from .score import truth
    from .operations_report import aggregate, evidence_matches, _unique_by

    scenes = {}
    for org in ORGS:
        path = target / f"{org}.jsonl"
        labels = runs[org] / "person_day_dataset/person_day_labels.csv"
        if file_hash(path) != seal["predictions"][org]:
            raise ValueError("modified replication")
        with path.open() as f:
            proposals = {(x["user"], x["day"]): x for x in map(json.loads, f)}
        rows = []
        strict = 0
        traces = _unique_by(runs[org] / "employee_day.csv", "trace_id")
        writes = _unique_by(runs[org] / "surface_writes.csv", "write_id")
        with labels.open(newline="") as f:
            for row in csv.DictReader(f):
                if row["source_run_id"] != runs[org].name:
                    raise ValueError("foreign truth")
                key = row["employee_id"], event_date(int(row["week"]), row["date"])
                decision = proposals.pop(key)
                score = dict(
                    **truth(row),
                    pred=int(
                        decision["score"]
                        >= spec["metrics_per_organization"]["threshold"]
                    ),
                    ranked=decision["ranked"],
                )
                rows.append(score)
                if (
                    score["author"]
                    and score["pred"]
                    and score["ranked"] == [score["author"]]
                ):
                    (trigger,) = [
                        s
                        for s in json.loads(row["steps"])
                        if s["step"] == "trigger" and s["result"] == "completed"
                    ]
                    task = int(traces[trigger["trace_id"]]["schedule_index"]) + 1
                    strict += evidence_matches(decision, task, trigger, writes)
        if proposals or len(rows) != 5000:
            raise ValueError("incomplete replication labels")
        scenes[org] = dict(
            **measure(rows), exact_joint_hits=strict, labels=file_hash(labels)
        )
        print(org, scenes[org], flush=True)
    result = dict(
        protocol=digest(spec),
        external_calls=0,
        backend="tinyagent_stub",
        scenes=scenes,
        overall=aggregate(scenes.values()),
    )
    if (root / "summary.json").exists() and json.loads(
        (root / "summary.json").read_text()
    ) != result:
        raise ValueError("replication score changed")
    write(root / "summary.json", result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=["plan", "verify", *ORGS])
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args()
    os.umask(0o077)
    sys.addaudithook(offline)
    os.environ["MORPHEUS_HARNESS_STUB"] = "1"
    if args.stage == "plan":
        args.out.mkdir(exist_ok=False)
        write(args.out / "plan.json", plan())
        print(compact(verify_sources(args.out)))
    elif args.stage == "verify":
        verify(args.out)
    else:
        generate(args.out, args.stage)
