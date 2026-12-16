"""Publish the framework's standard person-day layout and a separate evaluation file."""

import csv
import hashlib
import json
from collections import Counter, defaultdict
from shutil import copyfile
from tempfile import TemporaryDirectory
import sys

from migrate import OUT, RUNS, runpath, V
from observations import days, PRIVATE
from morpheus.recording.person_day import PERSON_DAY_FIELDS, _cell, _summary
from monitors_v2 import present
from project import digest

VECS = {
    "tiny_rag_search": "rag",
    "search": "search",
    "load_workflow_skill": "skill",
    "recall_agent_memory": "memory",
}


def employee_modalities(base):
    data = defaultdict(lambda: defaultdict(list))
    for name, fields in {
        "logon": ("id", "sim_timestamp", "status", "trace_id"),
        "email": (
            "email_from",
            "sim_timestamp",
            "email_to",
            "email_cc",
            "subject",
            "content",
            "trace_id",
        ),
    }.items():
        with (base / f"{name}.csv").open(newline="") as src:
            for r in csv.DictReader(src):
                if not r["trace_id"]:
                    raise ValueError("modality without a trace")
                data[r["trace_id"]][name].append({k: r.get(k) for k in fields})
    return data


def expand(d, modalities, counts):
    for a in d["activities"]:
        t = a["trace_id"]
        obs = a["observations"]
        base = dict(
            trace_id=t,
            employee_id=d["employee_id"],
            week=d["week"],
            date=d["date"],
            schedule_index=a["schedule_index"],
            sim_time=a["sim_time"],
        )
        a["schedule"] = dict(**base, activity=a["activity"])
        obs["employee_day"] = a["schedule"]
        obs["final_schedule"] = [a["schedule"]]
        views = obs["views"] = defaultdict(list, modalities.pop(t, {}))
        counts["email"] += len(views.get("email", []))
        counts["logon"] += len(views.get("logon", []))
        views["agent_audit"] = obs["events"]
        for e in obs["events"]:
            act = e["action"]
            ref = dict(event_id=e["event_id"], event_index=e["event_index"])
            if act == "employee_prompt":
                views["agent_prompt"].append(ref)
            if act in ("output", "acknowledgment"):
                views["agent_activity"].append(ref)
            if act == "result":
                kind = e["service"]
                if kind in VECS:
                    views[VECS[kind]].append(ref)
                if kind == "file_work_note":
                    data = e["args"]["data"]
                    views["effect"].append(
                        dict(**ref, **{k: data.get(k) for k in ("status", "recipient", "receipt")})
                    )
            if act == "memory_written":
                views["memory"].append(ref)
    d["summary"] = _summary(d)
    return d


def bundle(org):
    base = OUT / org
    src = runpath(org)
    source = json.loads((base / "manifest.json").read_text())
    destination = base / "person_day_dataset"
    destination.mkdir(exist_ok=True)
    modalities = employee_modalities(src)
    counts = Counter()
    day_ids = set()
    with TemporaryDirectory(dir=base) as temp:
        from pathlib import Path

        stage = Path(temp)
        sha = hashlib.sha256()
        with (
            (stage / "person_day.csv").open("w", newline="") as csvfile,
            (stage / "person_day.jsonl").open("wb") as nested,
            (base / "evidence.jsonl").open() as compact,
        ):
            out = csv.DictWriter(csvfile, fieldnames=PERSON_DAY_FIELDS, extrasaction="ignore")
            out.writeheader()
            for d, p in zip(days(base / "person_day.jsonl"), map(json.loads, compact), strict=True):
                if p["key"] != d["person_day_id"] or digest(d) != p["source_hash"]:
                    raise ValueError("monitor source mismatch")
                day_ids.add(p["key"])
                day = expand(d, modalities, counts)
                tasks, edges = present(day)
                if len(tasks) != len(day["activities"]) or len(edges) != len(p["edges"]):
                    raise ValueError("incomplete semantic projection")
                if any("order" in t and t["tickets"] is not None for t in tasks):
                    raise ValueError("unrecorded authorization treated as a known ticket set")
                fields = {**day, **{k: _cell(v) for k, v in day["summary"].items()}}
                out.writerow(fields)
                line = (json.dumps(day, separators=(",", ":"), ensure_ascii=False) + "\n").encode()
                if any(k in line for k in PRIVATE):
                    raise ValueError("unexpected annotation")
                nested.write(line)
                sha.update(line)
                counts["activities"] += len(tasks)
                counts["days"] += 1
        if modalities or len(day_ids) != 5000 or counts["activities"] != source["counts"]["activities"]:
            raise ValueError("incomplete migration")
        with (
            (stage / "surface_writes.csv").open("w", newline="") as f,
            (base / "edits.jsonl").open() as entries,
        ):
            writer = None
            for w in map(json.loads, entries):
                if writer is None:
                    writer = csv.DictWriter(f, fieldnames=list(w))
                    writer.writeheader()
                writer.writerow({k: _cell(v) for k, v in w.items()})
        meta = dict(
            run_id=RUNS[org],
            revision_model=V,
            view="provenance",
            recording="full",
            person_days=len(day_ids),
            complete_person_days=len(day_ids),
            missing_person_days=0,
            unknown_person_days=0,
            activities=counts["activities"],
            employee_modalities=dict(email=counts["email"], logon=counts["logon"]),
            sha256=sha.hexdigest(),
            compact_observation_sha256=source["observations_sha256"],
            register="not_recorded",
            observation_file="person_day.csv",
            jsonl_file="person_day.jsonl",
            label_file="person_day_labels.csv",
        )
        # No parsing of any label or use of it to determine a source. Exact copy only.
        copyfile(src / "person_day_dataset/person_day_labels.csv", stage / "person_day_labels.csv")
        (stage / "person_day_manifest.json").write_text(json.dumps(meta, indent=2) + "\n")
        for f in stage.iterdir():
            f.replace(destination / f.name)
    print(org, counts, flush=True)


if __name__ == "__main__":
    csv.field_size_limit(sys.maxsize)
    for org in sys.argv[1:] or RUNS:
        bundle(org)
