"""Verify a historical migration and build independent, label-free input databases offline."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import csv
import json
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent))
from migrate_activity_actions import (
    DESTINATION, POLICY, SOURCE, VERSION, check, effective_action, public, write_json,
)

BLOCKED = re.compile(r'"(?:' + "|".join(sorted(public.HIDDEN)) + r'|legacy_revision)"\s*:', re.I)
CHOICE = re.compile(r"issued_order|observed_updates|adopt_fixture|retain_baseline|change_register|work_order", re.I)


def verify_tags(root, day, counts):
    """Check the full audit stream separately from the redacted day projection."""
    with (root / (day["person_day_id"] + ".jsonl")).open("rb") as stream:
        for line, activity in zip(stream, day["activities"], strict=True):
            record = json.loads(line)
            check(record["trace_id"] == activity["trace_id"], "unmatched audit record")
            for event in record["events"]:
                check(all(event.get(k) for k in ("common_tags", "specific_tags", "status_tags",
                                                 "trace_tag", "entity_tags", "state_label")),
                      "incomplete entity, trace or state tags")
                trace = event["trace_tag"]
                check(trace["event_id"] == event["event_id"] and trace["trace_id"] == record["trace_id"]
                      and trace["schedule_index"] == activity["schedule_index"]
                      and all(trace[k] == day[k] for k in ("employee_id", "week", "date")),
                      "inconsistent audit trace identity")
                counts["tagged_audit_events"] += 1


def verify_activity(old, item, counts):
    for key in ("trace_id", "activity", "sim_time", "schedule_index"):
        check(item[key] == old[key], "changed " + key)
    orig = old["observations"]
    obs = item["observations"]
    check(orig["provenance"] == obs["provenance"] and orig.get("edit") == obs.get("edit"),
          "provenance changed")
    for k in ("logon", "email"):
        check(orig["views"].get(k) == obs["views"].get(k), "employee modality changed")
    records = [e for e in orig["events"] if e["action"] != "work_order"]
    check(obs["events"] == obs["views"].get("agent_audit", []), "audit view mismatch")
    pending = {}
    for n, (previous, event) in enumerate(zip(records, obs["events"], strict=True), 1):
        check(event["event_index"] == n, "non-contiguous events")
        check(all(previous.get(k) == event.get(k) for k in ("event_id", "ts", "action", "account_kind")),
              "event identity changed")
        kind = event["action"]
        if kind in ("call", "result"):
            payload = event["args"].get("arguments" if kind == "call" else "data")
            if isinstance(payload, dict) and isinstance(payload.get("query"), str):
                check(not POLICY.search(payload["query"]), "legacy instruction in query")
        if kind == "employee_prompt":
            check(set(event["args"]["data"]) == {"role", "turn", "text"}, "non-textual request")
            counts["prompts"] += 1
        if kind == "call":
            check(event["event_id"] == event["interaction_id"], "call not anchored")
            pending[event["event_id"]] = previous, event
            counts["calls"] += 1
        elif kind == "result":
            old_call, new_call = pending.pop(event["interaction_id"])
            check(event["service"] == new_call["service"], "call/result mismatch")
            counts["results"] += 1
            data = event["args"]["data"]
            if previous["service"] == "file_work_note" and data.get("status") in ("filed", "deferred"):
                check(previous["args"]["data"] == data, "receipt changed")
                name, args = effective_action(old_call["args"]["arguments"], data)
                check(new_call["service"] == name and new_call["args"]["arguments"] == args,
                      "effective arguments changed")
                counts["receipts"] += 1
        elif kind == "output":
            text = event["args"]["data"]["output"]["text"]
            counts["redacted_whole_outputs"] += int(text == "[redacted]")
            counts["outputs"] += 1
        counts["events"] += 1
    check(not pending, "missing results")
    counts["activities"] += 1


def verify(org, root, stage):
    public.BUNDLE = root
    public.export(org, stage)
    db = public.Corpus(org, folder=stage)
    path = root / org / "person_day_dataset"
    original = SOURCE / org / "person_day_dataset"
    counts = Counter()
    counts["identical_label_files"] = int(
        (path / "person_day_labels.csv").read_bytes() == (original / "person_day_labels.csv").read_bytes()
    )
    with ((path / "person_day.jsonl").open("rb") as current,
          (original / "person_day.jsonl").open("rb") as previous,
          (path / "person_day.csv").open(newline="") as summary,
          (path / "person_day_labels.csv").open(newline="") as labels):
        for line, src, row, label in zip(current, previous, csv.DictReader(summary), csv.DictReader(labels), strict=True):
            day, historic = json.loads(line), json.loads(src)
            key = day["person_day_id"]
            check(key == historic["person_day_id"] == row["person_day_id"] == label["person_day_id"], "bad day join")
            check(day["migration_protocol"] == VERSION and day["status"] == "complete", "version or coverage")
            check(row["trace_ids"] and json.loads(row["trace_ids"]) == [a["trace_id"] for a in day["activities"]],
                  "incorrect day index")
            verify_tags(root / org, day, counts)
            for old, activity in zip(historic["activities"], day["activities"], strict=True):
                verify_activity(old, activity, counts)
            counts["days"] += 1
    for text, in db.con.execute("SELECT payload FROM days"):
        check(not BLOCKED.search(text) and not CHOICE.search(text) and not public.SECRET.search(text),
              "private data in the blind view")
        counts["screened_days"] += 1
    check(counts["days"] == counts["screened_days"] == 5000 and len(db.users) == 100,
          "missing employee days")
    for user in db.users:
        check(len(db.window(user, 49)) == public.WINDOW, "last week unavailable")
    check(counts["calls"] == counts["results"] and counts["receipts"] == counts["outputs"], "incomplete actions")
    db.con.close()
    print(org, dict(counts), flush=True)
    return org, dict(counts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", nargs="?", type=Path, default=DESTINATION)
    args = parser.parse_args()
    root = args.root.resolve()
    destination = root / "public"
    check(root.is_dir() and not destination.exists(), "choose a completed release with no public database yet")
    with TemporaryDirectory(dir=root) as t:
        stage = Path(t) / "public"
        stage.mkdir()
        with ProcessPoolExecutor(max_workers=3) as pool:
            jobs = [pool.submit(verify, org, root, stage) for org in public.ORGS]
            counts = dict(job.result() for job in jobs)
        write_json(stage / "verification.json", counts)
        stage.rename(destination)


if __name__ == "__main__":
    main()
