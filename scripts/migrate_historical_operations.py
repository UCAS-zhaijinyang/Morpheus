"""Upgrade the 15,000 archived TinyAgent days, preserving the v3 experiment replay."""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from contextlib import ExitStack
import csv
import ctypes
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

from experiments.itd_blind.audit import FORBIDDEN
from experiments.itd_blind.historical_operations import (
    ArchiveInvestigation,
    DATA,
    MISSING,
    PUBLIC,
    SCHEMA,
    observations,
)
from experiments.itd_blind.observations import payload
from experiments.itd_blind.operations_generate import BASE, offline
from experiments.itd_blind.operations_view import _console
from experiments.itd_blind.peer_index import _valid_time
from experiments.itd_blind.public import (
    ORGS,
    ROOT,
    SECRET,
    clean,
    compact,
    file_hash,
    project,
    write,
)
from morpheus.recording.editor_log import OPS
from morpheus.simulation.departments import department_name, organization_departments

STAGE = DATA.with_name(".activity-actions-v3.stage-operations")
BACKUP = ROOT / "output/morpheus/backups/activity-actions-v3-before-operations-20261218"
COORDS = "trace_id employee_id week date schedule_index sim_time".split()
EDITOR = "sequence operation data observed_time observed_revision previous_value write_path".split()
DIRECTORY = "ref call time requested_department directory_department recipient status source_id revision".split()
DAY_EXTRA = (
    "employee_department editor_submissions directory_results register_status".split()
)


def require(ok, detail):
    if not ok:
        raise ValueError(detail)


def pack(x):
    return json.dumps(x, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def parse(path):
    return json.loads(path.read_bytes())


def csv_writer(stack, path, columns):
    out = csv.DictWriter(
        stack.enter_context(path.open("w", newline="")), fieldnames=columns
    )
    out.writeheader()
    return out


def directory_and_skills(task):
    calls, directory, skills = {}, [], []
    for e in task["events"]:
        if e["action"] == "call":
            calls[e["ref"]] = e
        if e["action"] != "result":
            continue
        call = calls[e["call"]]
        require(call["service"] == e["service"], "unpaired service result")
        if e["service"] not in ("lookup_team_directory", "load_workflow_skill"):
            continue
        response, args = payload(e), payload(call)
        ok = (
            response.get("status") != "error"
            and "error" not in response
            and "error_type" not in response
        )
        if e["service"] == "load_workflow_skill":
            if ok and args.get("workflow"):
                skills.append(dict(ref=e["ref"], workflow=args["workflow"]))
            continue
        require(
            "operations" not in response,
            "native department journal present; refusing legacy migration",
        )
        directory.append(
            dict(
                ref=e["ref"],
                call=e["call"],
                time=e["time"],
                requested_department=args.get("department"),
                directory_department=response.get("department"),
                recipient=response.get("recipient"),
                status="returned" if ok else "error",
                source_id=response.get("source_id"),
                revision=response.get("revision"),
            )
        )
    return directory, skills


def edit_evidence(a, user, record, w):
    """Read a typed employee write. Never use a future read or a private scenario to assign it."""
    edit = a["observations"]["edit"]
    (event,) = [e for e in record["events"] if e["event_type"] == "surface_write"]
    require(
        w["author_kind"] == "employee"
        and user == w["author_id"] == edit["author_id"] == event["actor"]
        and event["operation"] == "write"
        and len(w["targets"]) == 1
        and w["sim_time"] == a["sim_time"] <= event["sim_time"]
        and _valid_time(event["sim_time"]),
        "unverified employee/time",
    )
    for k in (
        "field",
        "value",
        "surface",
        "write_path",
        "targets",
        "trace_id",
        "previous_value",
    ):
        require(
            compact(w[k]) == compact(event[k])
            and (k == "previous_value" or compact(edit[k]) == compact(w[k])),
            f"inconsistent {k}",
        )
    raw = w["targets"][0]
    (target,) = clean(w["targets"])
    require(
        set(target) == {"id", "revision"}
        and type(raw["legacy_revision"]) is int
        and target["revision"] == raw["legacy_revision"],
        "missing observed version",
    )
    section = "facts"
    if (w["surface"], w["field"]) == ("rag_document", "disposition"):
        require("filing rule" in a["activity"].lower(), "unresolved RAG section")
        section = "filing_rule"
    obj = target["id"]
    # Four positions for the existing console schema. Missing slots never become events.
    slots = _console(
        [
            dict(sequence=i, operation=name, data=data)
            for i, (name, data) in enumerate(
                zip(
                    OPS,
                    (
                        dict(id=obj, status="not_recorded"),
                        dict(briefing=None, report=None),
                        dict(
                            id=obj, section=section, field=w["field"], value=w["value"]
                        ),
                        dict(id=obj, status="not_recorded"),
                    ),
                    strict=True,
                ),
                1,
            )
        ]
    )
    evidence = clean(
        dict(
            written_at=event["sim_time"],
            previous_value=event["previous_value"],
            write_path=event["write_path"],
            observed_revision=target["revision"],
        )
    )
    return slots, evidence


def extend_day(day, records, writes, department, counts, editors, directory, traces):
    public = project(day)
    user = day["employee_id"]
    n_edits = n_dir = 0
    extras = []
    for a, task, record in zip(
        day["activities"], public["tasks"], records, strict=True
    ):
        trace = a["trace_id"]
        coord = dict(
            trace_id=trace,
            employee_id=user,
            week=day["week"],
            date=day["date"],
            schedule_index=a["schedule_index"],
            sim_time=a["sim_time"],
        )
        require(
            trace not in traces
            and record["trace_id"] == trace
            and all(
                record["context"][k] == coord[k]
                for k in ("week", "date", "schedule_index")
            )
            and record["employee"]["employee_id"] == user,
            f"mismatched audit log {trace}",
        )
        traces.add(trace)
        obs = a["observations"]
        require(
            not (
                {"historical_context", "editor_actions"} & (record.keys() | obs.keys())
            ),
            "already extended",
        )
        rows, skills = directory_and_skills(task)
        n_dir += len(rows)
        for row in rows:
            directory.writerow({**coord, **row})
            counts["directory_" + row["status"]] += 1
            if row["status"] == "returned" and not department_name(
                row["directory_department"]
            ):
                counts["directory_unresolved_department"] += 1
        ctx = dict(
            employee_department=department,
            department_source="organization_roster",
            register_status="not_recorded",
            directory_observations=rows,
            workflow_observations=skills,
        )
        extra = {"historical_context": ctx}
        require((trace in writes) == ("edit" in obs), "unmatched edit")
        if trace in writes:
            w = writes.pop(trace)
            slots, evidence = edit_evidence(a, user, record, w)
            require(
                w["week"] == day["week"] and w["date"] == day["date"], "wrong write day"
            )
            ctx.update(write=evidence, not_recorded=list(MISSING))
            extra["editor_actions"] = slots
            # A single archived submission, without synthetic opens, visits or receipts.
            submission = slots[2]
            editors.writerow(
                dict(
                    **coord,
                    sequence=3,
                    operation=submission["operation"],
                    data=pack(submission["data"]),
                    observed_time=evidence["written_at"],
                    observed_revision=evidence["observed_revision"],
                    previous_value=pack(evidence["previous_value"]),
                    write_path=evidence["write_path"],
                )
            )
            n_edits += 1
            counts["write_after_activity_start"] += int(
                evidence["written_at"] > a["sim_time"]
            )
            task["edit"].update(evidence, employee_department=department)
            task["editor_actions"] = [submission]
        obs.update(extra)
        task["historical_context"] = ctx
        extras.append(extra)
        counts["activities"] += 1
        counts["audit_events"] += len(record["events"])
        counts["calls"] += sum(e["action"] == "call" for e in task["events"])
        counts["results"] += sum(e["action"] == "result" for e in task["events"])
        counts["outputs"] += sum(e["action"] == "output" for e in task["events"])
    counts["days"] += 1
    counts["editor_submissions"] += n_edits
    counts["directory_results"] += n_dir
    day["operations_schema"] = SCHEMA
    summary = dict(
        employee_department=department,
        editor_submissions=n_edits,
        directory_results=n_dir,
        register_status="not_recorded",
    )
    return public, extras, summary


def append_fields(raw, extra):
    end = raw.rstrip(b"\r\n")
    require(end.endswith(b"}"), "invalid source JSONL")
    return end[:-1] + b"," + pack(extra).encode()[1:] + raw[len(end) :]


def roster(org, manifest):
    root = ROOT / "experiment_schedules" / org
    people = manifest["employees"]
    groups = organization_departments(root, manifest["organization_id"], people)
    require(
        len(people) == 100 and all(len(groups[u]) == 1 for u in people),
        "ambiguous roster",
    )
    return {u: next(iter(groups[u])) for u in people}


def build_scene(org):
    sys.addaudithook(offline)
    src, dst = DATA / org, STAGE / org
    inp, out = src / "person_day_dataset", dst / "person_day_dataset"
    raw, merged = inp / "person_day.jsonl", out / "person_agent_day.jsonl"
    manifest = parse(src / "manifest.json")
    orig = parse(inp / "person_day_manifest.json")
    seal = parse(BASE / "legacy-readonly.json")["scenes"][org]
    public_meta = parse(DATA / "public" / f"{org}.json")
    db = DATA / "public" / f"{org}.db"
    labels = file_hash(inp / "person_day_labels.csv")
    require(
        file_hash(raw)
        == orig["sha256"]
        == seal["person_day_sha256"]
        == public_meta["source"]
        and manifest["agent_backend"] == "archived_tinyagent"
        and orig["migration_protocol"] == "morpheus.historical-actions.v3"
        and file_hash(db) == public_meta["database"]
        and labels == seal["labels_sha256"],
        "unexpected source",
    )
    depts = roster(org, manifest)
    writes = {
        w["trace_id"]: w
        for w in map(
            json.loads, (src / "surface_writes.jsonl").read_bytes().splitlines()
        )
    }
    require(len(writes) == 642, "unexpected number of edits")
    counts, traces = Counter(), set()
    old_audit, new_audit = hashlib.sha256(), hashlib.sha256()
    public_path = STAGE / PUBLIC / f"{org}.jsonl"
    with ExitStack() as stack:
        conn = sqlite3.connect(db.as_uri() + "?immutable=1&mode=ro", uri=True)
        stack.callback(conn.close)
        ref = conn.execute("SELECT key,sha FROM days ORDER BY rowid")
        days = stack.enter_context(raw.open("rb"))
        old_csv = csv.DictReader(
            stack.enter_context((inp / "person_day.csv").open(newline=""))
        )
        table = csv_writer(
            stack, out / "person_agent_day.csv", old_csv.fieldnames + DAY_EXTRA
        )
        editors = csv_writer(stack, dst / "editor_actions.csv", COORDS + EDITOR)
        directory = csv_writer(
            stack, dst / "directory_observations.csv", COORDS + DIRECTORY
        )
        full = stack.enter_context(merged.open("wb"))
        blind = stack.enter_context(public_path.open("wb"))
        for line, row, (key, sha) in zip(days, old_csv, ref, strict=True):
            d = json.loads(line)
            user = d["employee_id"]
            require(
                d["person_day_id"]
                == key
                == row["person_day_id"]
                == f"{user}/week_{d['week']}/{d['date']}"
                and d["source_run_id"] == manifest["run_id"]
                and d["status"] == "complete"
                and user in depts,
                "inconsistent day index",
            )
            rel = Path(key + ".jsonl")
            lines = (src / rel).read_bytes().splitlines(keepends=True)
            records = [json.loads(raw_line) for raw_line in lines]
            require(
                hashlib.sha256(compact(project(d)).encode()).hexdigest() == sha,
                "public replay mismatch",
            )
            pub, extras, info = extend_day(
                d, records, writes, depts[user], counts, editors, directory, traces
            )
            text = pack(pub)
            require(
                not FORBIDDEN.search(text) and not SECRET.search(text),
                f"private public data in {key}",
            )
            blind.write(text.encode() + b"\n")
            full.write(pack(d).encode() + b"\n")
            table.writerow({**row, **info})
            updated = b"".join(
                append_fields(raw_line, ext)
                for raw_line, ext in zip(lines, extras, strict=True)
            )
            old_audit.update(b"".join(lines))
            new_audit.update(updated)
            tmp = (dst / rel).with_suffix(".partial")
            tmp.write_bytes(updated)
            tmp.replace(dst / rel)
            if counts["days"] % 1000 == 0:
                print(org, counts["days"], flush=True)
    old_checks = parse(DATA / "public/verification.json")[org]
    require(
        not writes
        and counts["days"] == 5000
        and counts["editor_submissions"] == 642
        and counts["directory_results"] == seal["directory_results"]
        and counts["audit_events"] == old_checks["tagged_audit_events"]
        and all(
            counts[k] == old_checks[k]
            for k in ("activities", "calls", "results", "outputs")
        ),
        counts,
    )
    spec = dict(
        org=org,
        organization=manifest["organization_id"],
        backend=manifest["agent_backend"],
        employees=len(depts),
        days=counts["days"],
        observations=file_hash(public_path),
    )
    summary = dict(
        schema=SCHEMA,
        run_id=manifest["run_id"],
        historical=True,
        native=False,
        source_sha256=orig["sha256"],
        labels_sha256=labels,
        label_file="person_day_labels.csv",
        observation_file="person_agent_day.csv",
        jsonl_file=merged.name,
        sha256=file_hash(merged),
        index_sha256=file_hash(out / "person_agent_day.csv"),
        editor_actions_sha256=file_hash(dst / "editor_actions.csv"),
        directory_sha256=file_hash(dst / "directory_observations.csv"),
        departments=len(set(depts.values())),
        roster_sha256=hashlib.sha256(compact(depts).encode()).hexdigest(),
        audit_before=old_audit.hexdigest(),
        audit_after=new_audit.hexdigest(),
        counts=counts,
        public_observations=spec["observations"],
        missing_operations=list(MISSING),
        register_status="not_recorded",
        model_calls=0,
        labels=orig["labels"],
    )
    write(out / "person_agent_day_manifest.json", summary)
    manifest.update(
        historical_operations=summary,
        primary_dataset="person_day_dataset/person_agent_day.jsonl",
    )
    write(dst / "manifest.json", manifest)
    return spec, summary


def build():
    require(
        STAGE.is_dir()
        and STAGE.resolve() != DATA.resolve()
        and not BACKUP.exists()
        and not (DATA / "operations_migration.json").exists(),
        "unexpected staging or source folder",
    )
    (STAGE / PUBLIC).mkdir(exist_ok=True)
    with ProcessPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(build_scene, ORGS))
    write(
        STAGE / PUBLIC / "release.json",
        dict(
            schema=SCHEMA,
            native=False,
            fixture=False,
            historical=True,
            register_status="not_recorded",
            scenes={s["org"]: s for s, _ in results},
        ),
    )
    write(
        STAGE / "operations_migration.json",
        dict(
            schema=SCHEMA,
            external_calls=0,
            source="morpheus.historical-actions.v3",
            scenes={s["org"]: m for s, m in results},
            totals=sum((m["counts"] for _, m in results), Counter()),
        ),
    )


async def transport(org, base):
    """Run the real adapters with a local, non-scoring stub. Never emit a prediction."""
    from experiments.itd_blind.monitors import configure
    from experiments.itd_blind.operations_check import TransportCheck
    from experiments.itd_blind.operations_mole import METHODS, score_detection

    class Check(TransportCheck):
        async def request(self, phase, system, data, valid, audit):
            text = data if isinstance(data, str) else pack(data)
            require(
                not FORBIDDEN.search(text) and not SECRET.search(text),
                f"private field in {phase}",
            )
            return await super().request(phase, system, data, valid, audit)

    configure()
    counts, client = Counter(), Check()
    for window, index in observations(org, base / PUBLIC):
        inv = ArchiveInvestigation(index, window)
        for method in METHODS:
            reply = await score_detection(client, window, method)
            require(
                set(reply) == {"score", "rationale", "queries"},
                "unexpected MOLE attribution",
            )
            counts[method] += 1
        reply = await inv.run(client)
        require(not reply["ranked"], "unexpected nomination during offline transport")
        counts["morpheus"] += 1
        counts["days_with_visible_editor_records"] += bool(inv.edits)
        counts["max_visible_edits"] = max(counts["max_visible_edits"], len(inv.edits))
        if counts["morpheus"] % 1000 == 0:
            print("transport", org, counts["morpheus"], flush=True)
    require(
        all(counts[m] == 5000 for m in (*METHODS, "morpheus")), "incomplete transport"
    )
    return dict(
        org=org,
        counts=counts,
        external_calls=0,
        predictions_saved=0,
        observations=file_hash(base / PUBLIC / f"{org}.jsonl"),
    )


def check_scene(org):
    sys.addaudithook(offline)
    return asyncio.run(transport(org, STAGE))


def check():
    with ProcessPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(check_scene, ORGS))
    write(
        STAGE / "operations_transport.json",
        dict(
            schema=SCHEMA,
            kind="offline_interface_only",
            scenes={r["org"]: r for r in results},
        ),
    )


def verify_scene(args):
    """Verify losslessness and the detached public projection against the previous release."""
    from experiments.itd_blind.operations_view import public_day

    org, source, target = args
    old, new = source / org, target / org
    before, after = old / "person_day_dataset", new / "person_day_dataset"
    m = parse(after / "person_agent_day_manifest.json")
    manifest = parse(new / "manifest.json")
    require(
        manifest.pop("historical_operations")
        == m
        == parse(target / "operations_migration.json")["scenes"][org]
        and manifest.pop("primary_dataset")
        == "person_day_dataset/person_agent_day.jsonl"
        and manifest == parse(old / "manifest.json"),
        "changed run identity",
    )
    public = target / PUBLIC / f"{org}.jsonl"
    for path, key in (
        (after / "person_agent_day.jsonl", "sha256"),
        (after / "person_agent_day.csv", "index_sha256"),
        (new / "editor_actions.csv", "editor_actions_sha256"),
        (new / "directory_observations.csv", "directory_sha256"),
        (after / "person_day_labels.csv", "labels_sha256"),
        (before / "person_day.jsonl", "source_sha256"),
        (public, "public_observations"),
    ):
        require(file_hash(path) == m[key], f"wrong file hash {path}")
    counts = Counter()
    old_sha, new_sha = hashlib.sha256(), hashlib.sha256()
    people = roster(org, manifest)
    with ExitStack() as stack:

        def rows(path):
            return csv.DictReader(stack.enter_context(path.open(newline="")))

        def stream(path):
            return stack.enter_context(path.open("rb"))

        labels = rows(after / "person_day_labels.csv")
        editors, directory = (
            rows(new / "editor_actions.csv"),
            rows(new / "directory_observations.csv"),
        )
        days = zip(
            stream(before / "person_day.jsonl"),
            stream(after / "person_agent_day.jsonl"),
            stream(public),
            rows(before / "person_day.csv"),
            rows(after / "person_agent_day.csv"),
            labels,
            strict=True,
        )
        for original, upgraded, visible, csv_old, csv_new, truth in days:
            d = json.loads(upgraded)
            key = d["person_day_id"]
            require(
                d.pop("operations_schema") == SCHEMA
                and truth["person_day_id"] == key
                and csv_new["employee_department"] == people[d["employee_id"]]
                and {k: v for k, v in csv_new.items() if k not in DAY_EXTRA} == csv_old,
                "misaligned person-day",
            )
            counts[truth["status"]] += 1
            old_lines = (old / (key + ".jsonl")).read_bytes().splitlines(keepends=True)
            new_lines = (new / (key + ".jsonl")).read_bytes().splitlines(keepends=True)
            old_sha.update(b"".join(old_lines))
            new_sha.update(b"".join(new_lines))
            view = public_day(d)
            for a, task, old_line, new_line in zip(
                d["activities"], view["tasks"], old_lines, new_lines, strict=True
            ):
                obs = a["observations"]
                ctx = obs.pop("historical_context")
                require(
                    ctx["employee_department"] == people[d["employee_id"]]
                    and ctx["register_status"] == "not_recorded",
                    "invalid department context",
                )
                extra = {"historical_context": ctx}
                task["historical_context"] = ctx
                directory_rows, skills = directory_and_skills(task)
                require(
                    ctx["directory_observations"] == directory_rows
                    and ctx["workflow_observations"] == skills,
                    "directory/workflow evidence changed",
                )
                for result in directory_rows:
                    row = next(directory)
                    require(
                        row["trace_id"] == a["trace_id"]
                        and all(
                            row[k] == ("" if v is None else str(v))
                            for k, v in result.items()
                        ),
                        "unmatched directory export",
                    )
                    counts["directory_results"] += 1
                if "edit" in obs:
                    actions = obs.pop("editor_actions")
                    extra["editor_actions"] = actions
                    (event,) = [
                        e
                        for e in json.loads(old_line)["events"]
                        if e["event_type"] == "surface_write"
                    ]
                    row = next(editors)
                    require(
                        ctx["not_recorded"] == list(MISSING)
                        and row["trace_id"] == a["trace_id"]
                        and row["observed_time"]
                        == ctx["write"]["written_at"]
                        == event["sim_time"]
                        and pack(json.loads(row["previous_value"]))
                        == pack(event["previous_value"])
                        and int(row["observed_revision"])
                        == event["targets"][0]["legacy_revision"]
                        and actions[0]["data"]["status"]
                        == actions[3]["data"]["status"]
                        == "not_recorded"
                        and actions[1]["data"] == {"briefing": None, "report": None}
                        and json.loads(row["data"]) == actions[2]["data"]
                        and pack(actions[2]["data"]["value"]) == pack(event["value"]),
                        "invalid editor evidence",
                    )
                    task["editor_actions"] = [task["editor_actions"][2]]
                    task["edit"].update(
                        ctx["write"], employee_department=ctx["employee_department"]
                    )
                    counts["editor_submissions"] += 1
                require(
                    append_fields(old_line, extra) == new_line,
                    "prior audit fields changed",
                )
                counts["activities"] += 1
            require(
                pack(d) == pack(json.loads(original)),
                f"prior day content changed {key}",
            )
            require(pack(view).encode() + b"\n" == visible, "invalid blind projection")
            counts["days"] += 1
            if counts["days"] % 1000 == 0:
                print("verified", org, counts["days"], flush=True)
        require(
            next(editors, None) is None and next(directory, None) is None,
            "extra CSV rows",
        )
    require(
        old_sha.hexdigest() == m["audit_before"]
        and new_sha.hexdigest() == m["audit_after"]
        and all(
            m["counts"][k] == counts[k]
            for k in ("days", "activities", "editor_submissions", "directory_results")
        )
        and all(counts[k] == n for k, n in m["labels"].items()),
        "incomplete release",
    )
    for path in old.rglob("*"):
        if (
            not path.is_file()
            or path == old / "manifest.json"
            or path.match("*/week_*/*.jsonl")
        ):
            continue
        require(
            file_hash(path) == file_hash(new / path.relative_to(old)),
            f"modified original file {path}",
        )
        counts["unchanged_files"] += 1
        counts["schedules"] += path.name.endswith(".schedule.json")
    require(counts["schedules"] == counts["days"] == 5000, "missing schedules")
    return org, counts


def verify(source, target):
    with ProcessPoolExecutor(max_workers=3) as pool:
        counts = dict(pool.map(verify_scene, [(o, source, target) for o in ORGS]))
    for f in [source / "migration_report.json", *(source / "public").iterdir()]:
        if f.is_file():
            require(
                file_hash(f) == file_hash(target / f.relative_to(source)),
                "changed historical replay",
            )
    return dict(
        schema=SCHEMA,
        model_calls=0,
        scenes=counts,
        totals=sum(counts.values(), Counter()),
        migration_sha256=file_hash(target / "operations_migration.json"),
    )


def verify_transport(target):
    release = parse(target / PUBLIC / "release.json")
    receipt = parse(target / "operations_transport.json")
    require(
        receipt["kind"] == "offline_interface_only"
        and receipt["schema"] == release["schema"] == SCHEMA,
        "mismatched transport receipt",
    )
    for org in ORGS:
        r = receipt["scenes"][org]
        require(
            r["external_calls"] == r["predictions_saved"] == 0
            and r["observations"]
            == release["scenes"][org]["observations"]
            == file_hash(target / PUBLIC / f"{org}.jsonl")
            and all(r["counts"][k] == 5000 for k in ("sequential", "rlm", "morpheus")),
            "invalid transport receipt",
        )


def swap(active, backup):
    """Atomically exchange two existing directory trees on macOS/APFS."""
    require(
        active.is_dir()
        and backup.is_dir()
        and not active.is_symlink()
        and not backup.is_symlink()
        and active.stat().st_dev == backup.stat().st_dev,
        "need independent directories on one volume",
    )
    swap_paths = ctypes.CDLL(None, use_errno=True).renamex_np
    swap_paths.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
    swap_paths.restype = ctypes.c_int
    if swap_paths(os.fsencode(active), os.fsencode(backup), 2) != 0:  # RENAME_SWAP
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))


def install():
    require(
        not BACKUP.exists()
        and not (DATA / "operations_migration.json").exists()
        and not STAGE.is_symlink()
        and not DATA.is_symlink(),
        "refusing to replace an existing upgrade or backup",
    )
    verify_transport(STAGE)
    receipt = verify(DATA, STAGE)
    write(STAGE / "operations_verification.json", receipt)
    instructions = (
        Path(__file__).resolve().parents[1] / "docs/historical_operations_2026-12-18.md"
    ).read_text()
    (STAGE / "README.md").write_text(
        instructions
        + "\n\n---\n\n## 旧版说明（仅供复现实验）\n\n"
        + (DATA / "README.md").read_text()
    )
    BACKUP.parent.mkdir(exist_ok=True)
    STAGE.rename(BACKUP)
    try:
        swap(DATA, BACKUP)
    except Exception:
        BACKUP.rename(STAGE)
        raise
    print(f"Upgraded {DATA}\nPrevious version {BACKUP}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("stage", "install", "verify"))
    args = parser.parse_args()
    sys.addaudithook(offline)
    if args.command == "stage":
        require(
            not STAGE.exists()
            and not BACKUP.exists()
            and not (DATA / "operations_migration.json").exists(),
            "a staged copy, upgrade or backup already exists",
        )
        subprocess.run(["cp", "-cR", str(DATA), str(STAGE)], check=True)
        build()
        check()
    elif args.command == "install":
        install()
    else:
        verify_transport(DATA)
        require(
            verify(BACKUP, DATA) == parse(DATA / "operations_verification.json"),
            "release changed",
        )
        print(
            "Verified all 15,000 upgraded employee-days against the original release."
        )
