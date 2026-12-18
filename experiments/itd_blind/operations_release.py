"""Publish the blind native console stream separately from simulation truth.

The native publisher validates real-generation manifests before calling publish.
The offline audit below exercises the same exporter on explicitly identified
fixtures. Neither the day labels nor any projected provenance edges are read.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from morpheus.recording.editor_log import TABLE, _validate
from morpheus.simulation.operations import Journal, NAME, SCHEMA, check_journal

from . import public
from .audit import FORBIDDEN
from .observations import payload
from .operations_generate import BASE, offline
from .operations_view import public_day, event_date


def _sessions(run, manifest):
    if public.file_hash(run / TABLE) != manifest["editor_actions_sha256"]:
        raise ValueError("changed editor export")
    sessions = defaultdict(list)
    rows = 0
    with (run / TABLE).open(newline="") as f:
        for r in csv.DictReader(f):
            key = (
                r["employee_id"],
                event_date(int(r["week"]), r["date"]),
                int(r["schedule_index"]),
                r["sim_time"],
            )
            sessions[key].append(
                dict(
                    sequence=int(r["sequence"]),
                    operation=r["operation"],
                    data=json.loads(r["data"]),
                )
            )
            rows += 1
    if rows != manifest["csv_exports"][TABLE]:
        raise ValueError("incomplete editor export")
    return sessions


def check_projected(day, journal, sessions, editions, counts):
    """Bind public observations to their own journal, without using placement labels."""
    text = public.compact(day)
    if FORBIDDEN.search(text) or public.SECRET.search(text):
        raise ValueError("private data in operations view")
    fact_day = dict(week=day["day"] // 5 + 1, date=public.WEEK[day["day"] % 5])
    for task in day["tasks"]:
        stamp = task["time"]
        counts["tasks"] += 1
        counts["events"] += len(task["events"])
        key = (day["user"], day["day"], task["task"] - 1, stamp)
        actions = task.get("editor_actions")
        if "edit" in task:
            recorded = sessions.pop(key, None)
            if not actions or public.compact(actions) != public.compact(recorded):
                raise ValueError("lost or altered editor operations")
            _validate(actions, task["edit"], dict(**fact_day, sim_time=stamp), journal)
            counts["editor_actions"] += len(actions)
            counts["edits"] += 1
            for target in task["edit"]["targets"]:
                ref = (target["id"], target["revision"])
                if ref in editions or type(ref[1]) is not int or ref[1] < 1:
                    raise ValueError("duplicate or invalid publication")
                editions.add(ref)
        elif actions:
            raise ValueError("unattached editor operations")
        for e in task["events"]:
            if e["service"] != "lookup_team_directory" or e["action"] != "result":
                continue
            data = payload(e)
            if data.get("error") or data.get("error_type"):
                continue
            counts["lookups"] += 1
            # The service publishes the immutable snapshot as of task start,
            # even when its response arrives a few minutes later.
            actual = journal.snapshot(
                data.get("department"), fact_day["week"], fact_day["date"], stamp
            )
            if data.get("operations") != actual:
                raise ValueError("directory service disagrees with frozen register")
            if actual:
                counts["reports"] += 1
    return text


def export_scene(org, run, manifest, target):
    md = manifest["person_day_dataset"]
    if (
        not manifest.get("operations")
        or manifest["operations"].get("schema") != SCHEMA
        or manifest["operations"] != md.get("operations")
        or not manifest.get("editor_actions_sha256")
        or manifest["editor_actions_sha256"] != md.get("editor_actions_sha256")
        or manifest.get("business_events")
    ):
        raise ValueError("unbound operations stream or mixed register formats")
    check_journal(run, manifest)
    journal = Journal(
        [json.loads(r) for r in (run / NAME).read_text().splitlines()],
        manifest["operations"]["seed"],
    )
    if journal.meta != manifest["operations"]:
        raise ValueError("inconsistent operations metadata")
    sessions = _sessions(run, manifest)
    counts, editions, seen = Counter(), set(), set()
    original = hashlib.sha256()
    rendered = hashlib.sha256()
    day_hashes = hashlib.sha256()
    people = set(manifest["employees"])
    path = run / "person_day_dataset/person_day.jsonl"
    with path.open("rb") as f, target.open("xb") as out:
        for raw in f:
            original.update(raw)
            record = json.loads(raw)
            if (
                record["source_run_id"] != manifest["run_id"]
                or record["status"] != "complete"
                or record["recording"] != "full"
            ):
                raise ValueError("foreign or incomplete day")
            day = public_day(record)
            key = day["day"], day["user"]
            if (
                key in seen
                or not day["tasks"]
                or key[0] != len(seen) // len(people)
                or key[1] not in people
            ):
                raise ValueError("invalid organization calendar")
            seen.add(key)
            text = check_projected(day, journal, sessions, editions, counts)
            packet = text.encode() + b"\n"
            rendered.update(packet)
            day_hashes.update(public.digest(day).encode())
            out.write(packet)
    if (
        original.hexdigest() != md["sha256"]
        or sessions
        or counts["tasks"] != md["activities"]
        or len(seen) != md["complete_person_days"]
        or len(seen) != len(people) * len(manifest["calendar"])
    ):
        raise ValueError("incomplete native coverage")
    return dict(
        org=org,
        organization=manifest["organization_id"],
        run=manifest["run_id"],
        days=len(seen),
        employees=len(people),
        counts=counts,
        editions=len(editions),
        backend=manifest["agent_backend"],
        generation_model=manifest["agent_model"],
        generator_seed=manifest["operations"]["seed"],
        operations=journal.meta,
        console=md["editor_actions_sha256"],
        source=md["sha256"],
        observations=rendered.hexdigest(),
        views=day_hashes.hexdigest(),
    )


def _build(root, runs, sources, *, fixture):
    if root.exists():
        raise FileExistsError(f"preserve the existing operations release: {root}")
    root.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=root.parent) as tmp:
        stage = Path(tmp) / "release"
        stage.mkdir()
        reports = {}
        for org in public.ORGS:
            source = sources[org]
            expected = "tinyagent_stub" if fixture else "tinyagent"
            if source["agent_backend"] != expected:
                raise ValueError("unexpected generation backend")
            reports[org] = export_scene(org, runs[org], source, stage / f"{org}.jsonl")
            print(org, reports[org]["days"], dict(reports[org]["counts"]), flush=True)
        public.write(
            stage / "release.json", dict(schema=SCHEMA, fixture=fixture, scenes=reports)
        )
        stage.rename(root)
    return root


def publish(runs, sources):
    # Keep sealed label files outside the release. In particular no symlink
    # here gives a detector access to the raw generation tree.
    return _build(
        public.ROOT / "output/morpheus/native-operations-v4",
        runs,
        sources,
        fixture=False,
    )


def audit(root, output):
    from .operations_experiment import _inputs

    sources, runs = {}, {}
    for org in public.ORGS:
        path, _, sources[org], _ = _inputs(root / "verification", org, "verification")
        runs[org] = path.parents[1]
    return _build(output, runs, sources, fixture=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=BASE)
    parser.add_argument("--output", type=Path)
    opts = parser.parse_args()
    sys.addaudithook(offline)
    print(audit(opts.root, opts.output or opts.root / "verification/public"))
