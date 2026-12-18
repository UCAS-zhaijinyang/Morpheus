"""Generate independent scoped runs. Local symbolic simulation is the default."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

BASE = Path(__file__).resolve().parents[2]
WORK = BASE.parent
OUT = WORK / "output/itd/v2"


def generate(org, resume=None, backend="symbolic", workers=1):
    source = WORK / "experiment_schedules" / org
    meta = json.loads((source / "scenario_manifest.json").read_text())
    dest = (OUT if backend == "symbolic" else OUT / "tinyagent") / org
    existing = sorted(dest.glob("run_*/manifest.json"))
    if existing and not resume:
        if len(existing) == 1:
            run = json.loads(existing[0].read_text())
            if (
                run["status"] == "completed"
                and run.get("revision_model") == "scheduled-v2"
                and run["agent_backend"] == backend
                and run["change_seed"] == 17
                and (existing[0].parent / "person_day_dataset/person_day.jsonl").is_file()
            ):
                print("Existing completed run retained:", existing[0].parent)
                return
        raise ValueError("Run directory already populated. Select an interrupted run with --resume.")
    if resume and (Path(resume).name != resume or not resume.startswith("run_")):
        raise ValueError("expected a run directory name")
    if workers < 1:
        raise ValueError("workers must be positive")
    dest.mkdir(exist_ok=True, parents=True)
    cfg = dest / "placements.jsonl"
    # Migrate the vocabulary of the December schedule plan. No generated
    # outcomes or sealed daily/source annotations are consulted.
    old = {"malicious": "deliberate", "negligent": "careless", "none": "unchanged"}
    with (source / "threat_placements.jsonl").open() as src:
        rows = [json.loads(x) for x in src]
    for row in rows:
        row["intent"] = old.get(row["intent"], row["intent"])
    cfg.write_text("".join(json.dumps(row) + "\n" for row in rows))
    command = [
        sys.executable,
        str(BASE / "src/execute_horizon.py"),
        "--legacy",
        "--profile-dir",
        str(source / "generated_members"),
        "--schedule-dir",
        str(source / "init_schedule"),
        "--output-dir",
        str(dest),
        "--placement-file",
        str(cfg),
        "--weeks",
        "10",
        "--recording",
        "full",
        "--agent-backend",
        backend,
        "--workers",
        str(workers),
        "--change-seed",
        "17",
        "--business-changes",
    ]
    if backend == "tinyagent":
        command.extend(["--agent-model", "deepseek-v4.1-flash"])
    if resume:
        command.extend(["--resume-run", resume])
    env = dict(
        os.environ,
        MORPHEUS_COMPANY_ID=meta["company_id"],
        MORPHEUS_WORK_DAYS=",".join(meta["work_days"]),
    )
    print("Generating", org, flush=True)
    with (dest / "generation.log").open("a") as log:
        subprocess.run(command, cwd=BASE, env=env, stdout=log, stderr=log, check=True)
    print("Finished", org, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("org", choices=("internet", "finance", "ai"))
    parser.add_argument("--resume")
    parser.add_argument("--backend", choices=("symbolic", "tinyagent"), default="symbolic")
    parser.add_argument("--workers", type=int, default=1)
    args = parser.parse_args()
    generate(args.org, args.resume, args.backend, args.workers)
