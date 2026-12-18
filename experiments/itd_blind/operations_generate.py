"""Generate isolated offline TinyAgent checks with the original schedules and placements."""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
from pathlib import Path
import sys
import time

from .public import HERE, ORGS, OUT, ROOT, digest, file_hash, write


BASE = OUT / "activity-actions-v3/operations-v4"
PROTOCOL = dict(
    purpose="Offline development acceptance for new native operations, not an estimate on historical or live LLM data",
    scope=list(ORGS),
    schedules="All 100 employees x 50 days per organization with the original 1000 placements per organization",
    mode="TinyAgent with local FixtureModel, no model service",
    development=dict(operations_seed=17, change_seed=17, weeks=[1]),
    verification=dict(
        operations_seed=253161263, change_seed=189148929, weeks=list(range(1, 11))
    ),
    decisions="One prediction per employee-day, freeze all before opening any evaluation table, no tuning on verification examples",
    metrics_per_organization=dict(
        precision_min=0.8, recall_min=0.8, joint_top1_min=0.8, threshold=0.5
    ),
    joint_top1_denominator="All completed threat trigger days with a human source including misses and abstentions",
    controls="Do not name a person for unexecuted, competing or non-human-only sources. Reject malformed evidence.",
    historical_data="Read only. No retroactive annotation or relabeling.",
)


def offline(event, args):
    if event == "socket.connect" and isinstance(args[1], tuple):
        if not ipaddress.ip_address(args[1][0]).is_loopback:
            raise RuntimeError(
                "external network disabled during the offline experiment"
            )


def generator_digest():
    repo = HERE.parents[1]
    sources = sorted((repo / "src/morpheus").rglob("*.py")) + [
        repo / "config/enterprise_documents.json",
        repo / "config/enterprise_skills.json",
        Path(__file__).resolve(),
    ]
    return digest({str(p.relative_to(repo)): file_hash(p) for p in sources})


def generate(root, org, phase):
    from morpheus.cli import context
    from morpheus.simulation.walk import build_parser, run_schedules

    schedule = ROOT / "experiment_schedules" / org
    spec = json.loads((schedule / "scenario_manifest.json").read_text())
    context.company_id = spec["company_id"]
    context.work_days = tuple(spec["work_days"])
    config = PROTOCOL[phase]
    out = root / phase / org
    out.mkdir(parents=True, exist_ok=False)
    os.environ["MORPHEUS_FILE_ROOT"] = str(out / "employee-files")
    path = schedule / "threat_placements.jsonl"
    original = path.read_bytes().splitlines(keepends=True)
    if (
        len(original) != 1000
        or len(list((schedule / "generated_members").glob("*.jsonc"))) != 100
        or spec["work_days"] != "Monday Tuesday Wednesday Thursday Friday".split()
    ):
        raise ValueError("expected the three original 100 x 50 schedules")
    selected = [r for r in original if json.loads(r)["week"] in config["weeks"]]
    placements = out / "placements.jsonl"
    placements.write_bytes(b"".join(selected))
    if phase == "verification" and placements.read_bytes() != path.read_bytes():
        raise ValueError("verification requires every original placement")
    profiles = schedule / "generated_members"
    plan = schedule / "init_schedule"
    originals = [
        *profiles.glob("*.jsonc"),
        *plan.glob("week_*/*.json"),
        *sorted((schedule / "team").glob("*.json")),
        schedule / "scenario_manifest.json",
        path,
    ]
    source = generator_digest()
    write(
        out / "inputs.json",
        dict(
            phase=phase,
            generator=source,
            settings=config,
            placements=len(selected),
            original_digest=digest(
                {str(p.relative_to(schedule)): file_hash(p) for p in originals}
            ),
            placements_sha256=file_hash(placements),
            protocol=digest(PROTOCOL),
        ),
    )
    args = build_parser(horizon=True).parse_args(
        [
            "--profile-dir",
            str(profiles),
            "--schedule-dir",
            str(plan),
            "--output-dir",
            str(out),
            "--weeks",
            str(len(config["weeks"])),
            "--workers",
            "2",
            "--agent-backend",
            "tinyagent",
            "--placement-file",
            str(placements),
            "--business-changes",
            "--operations",
            "--change-seed",
            str(config["change_seed"]),
            "--operations-seed",
            str(config["operations_seed"]),
        ]
    )
    start = time.monotonic()
    run, manifest = run_schedules(args, horizon=True)
    if source != generator_digest():
        raise RuntimeError("simulation code changed during generation")
    if (
        manifest["agent_backend"] != "tinyagent_stub"
        or manifest["placements"] != len(selected)
        or manifest["person_day_dataset"]["complete_person_days"]
        != 500 * len(config["weeks"])
    ):
        raise RuntimeError("incomplete or unexpected development run")
    print(
        org,
        run.name,
        "completed",
        manifest["events"],
        "activities in",
        round(time.monotonic() - start, 2),
        "seconds",
        flush=True,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=BASE)
    parser.add_argument("--org", choices=ORGS, required=True)
    parser.add_argument(
        "--phase", choices=("development", "verification"), required=True
    )
    args = parser.parse_args()
    sys.addaudithook(offline)
    os.environ["MORPHEUS_HARNESS_STUB"] = "1"
    args.root.mkdir(parents=True, exist_ok=True)
    protocol = args.root / "protocol.json"
    if not protocol.exists():
        write(protocol, PROTOCOL)
    if json.loads(protocol.read_text()) != PROTOCOL:
        raise ValueError("development protocol changed")
    generate(args.root, args.org, args.phase)


if __name__ == "__main__":
    main()
