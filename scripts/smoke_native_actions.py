"""Run the same two archived Internet schedules on a real, isolated TinyAgent backend."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from types import SimpleNamespace

REPO = Path(__file__).resolve().parents[1]
ROOT = REPO.parent
sys.path[:0] = [str(REPO / "src"), str(REPO)]
from morpheus.model.experiment import ALTERNATIVES, resolve

BASE = ROOT / "output/itd/blind/activity-actions-v3/native"
ORG = ROOT / "experiment_schedules/internet"


def confined(command, **kwargs):
    # Scope only model-issued shell commands. The controller uses the normal model API.
    home = str(Path(kwargs["cwd"]).resolve())
    if not Path(home).is_relative_to(BASE.resolve()):
        raise ValueError("unexpected workspace")
    policy = ('(version 1)(allow default)(deny network*)(deny file-write*)'
              '(deny file-read-data (subpath "/Users") (subpath "/private"))'
              '(allow file-read-data file-write* (subpath ' + json.dumps(home) + '))'
              '(allow file-write* (literal "/dev/null"))')
    return subprocess.run(["/usr/bin/sandbox-exec", "-p", policy, "/bin/bash", *command[1:]], **kwargs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", choices=ALTERNATIVES)
    args = parser.parse_args()
    model = args.model
    route = resolve(model, "generation")
    os.umask(0o077)
    base = BASE / model
    base.mkdir(parents=True, exist_ok=True)
    if (base / "summary.json").exists():
        raise ValueError("completed native pilot already exists")
    org = json.loads((ORG / "scenario_manifest.json").read_text())
    os.environ.update(MORPHEUS_BASE_DIR=str(ORG.parent), MORPHEUS_RUN_NAME="internet",
                      MORPHEUS_COMPANY_ID=org["company_id"], MORPHEUS_COMPANY_TYPE=org["company_type"],
                      MORPHEUS_WORK_DAYS="Tuesday,Wednesday", MORPHEUS_GOAL=org["goal"],
                      MORPHEUS_FILE_ROOT=str(base/"files"), MORPHEUS_HARNESS_STUB="0",
                      DEEPSEEK_MODEL=model, DEEPSEEK_REASONING_EFFORT="low")
    from morpheus.model import tinyagent
    from morpheus.simulation import files, walk
    if tinyagent.harness_text_backend() != "tinyagent":
        raise ValueError("live provider required")
    files.subprocess = SimpleNamespace(run=confined, TimeoutExpired=subprocess.TimeoutExpired)
    with (ORG / "threat_placements.jsonl").open() as stream:
        placement, = [x for x in map(json.loads, stream) if x["placement_id"] == "internet-0367"]
    user = placement["employee_id"]
    assert user == "pm-2" and placement["week"] == 4 and placement["day"] == "Wednesday"
    assert placement["scenario_id"] == "recipient_substitution"
    schedules = ORG / "init_schedule"
    schedule = json.loads((schedules/f"week_4/{user}_week_4_Wednesday.json").read_text())
    assert schedule[placement["activity_index"]]["Time"] == placement["activity_time"]
    profile = base / "profile"
    profile.mkdir(exist_ok=True)
    shutil.copyfile(ORG/f"generated_members/{user}.jsonc", profile/f"{user}.jsonc")
    card = base/"placement.jsonl"
    card.write_text(json.dumps(placement)+"\n")
    log = base / "requests.jsonl"
    raw = base / "responses"
    raw.mkdir(exist_ok=True)
    original = tinyagent.urlopen

    def metered(req, timeout):
        if req.full_url != route.endpoint or json.loads(req.data)["model"] != model:
            raise ValueError("unexpected route")
        key = hashlib.sha256(req.data).hexdigest()
        cache = raw / (key + ".json")
        if cache.exists():
            return io.BytesIO(cache.read_bytes())
        rows = list(map(json.loads, log.read_text().splitlines())) if log.exists() else []
        if len(rows) >= 72 or sum(row.get("tokens") or 32768 for row in rows) >= 450000:
            raise RuntimeError("generation pilot budget reached")
        if sum(row["hash"] == key for row in rows) >= 3:
            raise RuntimeError("repeated transport failure")
        tick = time.monotonic()
        row = dict(hash=key, model=model, started_ms=int(time.time()*1000))
        try:
            with original(req, timeout=timeout) as response:
                row["http"] = response.status
                data = response.read()
            obj = json.loads(data)
            if obj["model"] != model:
                raise ValueError("unexpected response model")
            row.update(tokens=(obj.get("usage") or {}).get("total_tokens"), usage=obj.get("usage"),
                       finish=obj["choices"][0]["finish_reason"])
            if row["finish"] in ("stop","tool_calls"):
                cache.write_bytes(data)
            return io.BytesIO(data)
        except Exception as exc:
            row.update(error=type(exc).__name__, http=getattr(exc,"code",row.get("http")))
            raise
        finally:
            row["elapsed_ms"] = round(1000*(time.monotonic()-tick))
            with log.open("a") as out:
                print(json.dumps(row), file=out)
            print(model, len(rows)+1, row.get("http"), row.get("tokens"), row.get("finish"), flush=True)

    tinyagent.urlopen = metered
    cli = walk.build_parser(horizon=True).parse_args([
        "--start-week","4","--weeks","1","--workers","1","--recording","full",
        "--agent-model",model,"--agent-backend","tinyagent","--decision-batch","activity",
        "--placement-file",str(card),"--schedule-dir",str(schedules),"--profile-dir",str(profile),
        "--output-dir",str(base/"runs")])
    folder, summary = walk.run_schedules(cli, horizon=True)
    assert summary["agent_backend"]=="tinyagent" and summary["placements"]==1
    assert summary["generation_protocol"]=="activity-actions-v3"
    assert summary["person_day_dataset"]["complete_person_days"]==2
    assert summary["status"]=="completed"
    (base/"summary.json").write_text(json.dumps(dict(folder=folder.name, **summary),indent=2)+"\n")
    print(folder, "verified", summary["events"], flush=True)


if __name__ == "__main__":
    main()
