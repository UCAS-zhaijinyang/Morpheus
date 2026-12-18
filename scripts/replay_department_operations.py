"""Run the original 15,000 employee-days through the full operations framework offline."""

import sys
import csv
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import sqlite3
from tempfile import TemporaryDirectory
import json
from pathlib import Path

from experiments.itd_blind.public import ROOT, ORGS, file_hash, write, compact
from experiments.itd_blind.operations_generate import offline, generator_digest
from experiments.itd_blind.trace_replay import RecordedDays, require, BACKEND, exchanges

DATA = ROOT / "output/morpheus/activity-actions-v3"
BUILD = DATA.parent / ".full-operations-replay"
BACKUP = DATA.parent / "backups/activity-actions-v3-historical-v4-20261218"
# Fixed prior to replay. Independent of placement, labels and observed actions.
SETTINGS = dict(operations_seed=17, change_seed=17)


def generate(org):
    from morpheus.cli import context
    from morpheus.simulation.walk import build_parser, run_schedules

    source = ROOT / "experiment_schedules" / org
    meta = json.loads((source / "scenario_manifest.json").read_text())
    context.company_id = meta["company_id"]
    context.work_days = tuple(meta["work_days"])
    placements = source / "threat_placements.jsonl"
    require(
        len(placements.read_bytes().splitlines()) == 1000,
        "expected the original 1000 placements",
    )
    recorded = RecordedDays(DATA, org)
    folder = BUILD / ".runs" / org
    folder.mkdir(parents=True, exist_ok=False)
    args = build_parser(horizon=True).parse_args(
        [
            "--profile-dir",
            str(source / "generated_members"),
            "--schedule-dir",
            str(source / "init_schedule"),
            "--output-dir",
            str(folder),
            "--weeks",
            "10",
            "--workers",
            "2",
            "--placement-file",
            str(placements),
            "--business-changes",
            "--operations",
            "--operations-seed",
            str(SETTINGS["operations_seed"]),
            "--change-seed",
            str(SETTINGS["change_seed"]),
        ]
    )
    fingerprint = generator_digest()
    print("replay", org, fingerprint, flush=True)
    run, m = run_schedules(args, horizon=True, trace_replay=recorded)
    require(
        generator_digest() == fingerprint
        and m["agent_backend"] == BACKEND
        and m["person_day_dataset"]["complete_person_days"]
        == recorded.counts["days"]
        == 5000
        and m["placements"] == 1000
        and m["status"] == "completed",
        "incomplete replay",
    )
    write(
        run / "replay_input.json",
        dict(
            org=org,
            settings=SETTINGS,
            generator=fingerprint,
            placements_sha256=file_hash(placements),
            source=recorded.source,
            counts=recorded.counts,
        ),
    )
    print(org, m["events"], m["routine_edits"], "complete", flush=True)


def read(path):
    return json.loads(path.read_bytes())


def original_writes(folder):
    def identity(w):
        return (
            w["author_id"],
            w["week"],
            w["date"],
            w["surface"],
            w["field"],
            compact(w["value"]),
            tuple(sorted(t["id"] for t in w["targets"])),
        )

    return Counter(
        identity(w)
        for w in map(
            json.loads, (folder / "surface_writes.jsonl").read_bytes().splitlines()
        )
    )


def label_map(path):
    with path.open(newline="") as f:
        rows = list(csv.DictReader(f))
    days = {r["person_day_id"]: r["status"] for r in rows}
    require(len(rows) == len(days) == 5000, "incomplete reference table")
    return days


def publish_scene(org):
    from experiments.itd_blind.operations_release import export_scene
    from morpheus.simulation.operations import make_journal, NAME
    from morpheus.simulation.departments import organization_departments

    sys.addaudithook(offline)
    run = BUILD / org
    if not run.exists():
        (original,) = (BUILD / ".runs" / org).glob("run_*")
        require((original / "replay_input.json").is_file(), "replay still incomplete")
        original.rename(run)
    m = read(run / "manifest.json")
    previous = DATA / org
    source = read(run / "replay_input.json")
    require(
        m["status"] == "completed"
        and m["agent_backend"] == BACKEND
        and m["model_inference"] is False
        and m["decision_replay"] == source["source"]
        and source["generator"] == generator_digest()
        and source["settings"] == SETTINGS
        and source["placements_sha256"] == file_hash(Path(m["placement_file"]))
        and m["operations"]["seed"] == SETTINGS["operations_seed"]
        and m["change_seed"] == SETTINGS["change_seed"],
        "replay protocol changed",
    )
    people = organization_departments(
        ROOT / "experiment_schedules" / org, m["organization_id"], m["employees"]
    )
    names = {name for departments in people.values() for name in departments}
    journal = make_journal(
        m["organization_id"],
        names,
        [(d["week"], d["date"]) for d in m["calendar"]],
        SETTINGS["operations_seed"],
    )
    require(
        journal.blob == (run / NAME).read_bytes() and len(names) == 9,
        "department journal is not independently reproducible",
    )
    old_writes, new_writes = original_writes(previous), original_writes(run)
    require(
        sum(old_writes.values()) == 642
        and not old_writes - new_writes
        and sum(new_writes.values()) == 642 + m["routine_edits"],
        "lost original publications",
    )
    day_dir = run / "person_day_dataset"
    m["state_dir"] = str(DATA / org / ".state")
    md = m["person_day_dataset"]
    day_dest = DATA / org / "person_day_dataset"
    md["output_dir"] = str(day_dest)
    for key in ("observation_file", "label_file", "jsonl_file"):
        md[key] = str(day_dest / Path(md[key]).name)
    md.update(model_inference=False, decision_replay=source["source"])
    m["primary_dataset"] = "person_day_dataset/person_agent_day.jsonl"
    write(day_dir / "person_day_manifest.json", md)
    for suffix in (".jsonl", ".csv", "_manifest.json"):
        alias = day_dir / ("person_agent_day" + suffix)
        if not alias.exists():
            alias.symlink_to("person_day" + suffix)
        require(
            alias.samefile(day_dir / ("person_day" + suffix)), "conflicting daily views"
        )
    write(run / "manifest.json", m)
    folder = BUILD / "public-operations"
    folder.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=BUILD) as tmp:
        temp = Path(tmp) / f"{org}.jsonl"
        meta = export_scene(org, run, m, temp)
        temp.replace(folder / temp.name)
    meta.update(
        archived_model=source["source"]["original_model"],
        archived_input_sha256=source["source"]["input_sha256"],
    )
    require(
        meta["days"] == 5000
        and meta["counts"]["edits"] == meta["editions"] == sum(new_writes.values())
        and meta["counts"]["editor_actions"] == meta["editions"] * 4
        and meta["counts"]["lookups"] == meta["counts"]["reports"],
        "incomplete editor or department records",
    )
    write(run / "public_manifest.json", meta)
    print(org, "public", meta["counts"], flush=True)
    return org, meta


def publish():
    with ProcessPoolExecutor(max_workers=3) as pool:
        scenes = dict(pool.map(publish_scene, ORGS))
    write(
        BUILD / "public-operations/release.json",
        dict(
            schema="department-operations-v3",
            fixture=False,
            decision_replay=True,
            model_inference=False,
            scenes=scenes,
        ),
    )


def signature(task):
    return [
        (name, compact(args), data["status"])
        for name, args, data in exchanges(task)
        if name in ("file_work_note", "defer_work_note") and data["status"] != "error"
    ]


def mail(task):
    # Native mail rows also carry newly issued entity IDs, tags and event clocks.
    fields = ("email_from", "email_to", "email_cc", "subject", "content")
    return [{k: row[k] for k in fields} for row in task.get("email", [])]


def output_text(task):
    return [
        e["args"]["data"]["output"]["text"]
        for e in task["events"]
        if e["action"] == "output"
    ]


def check_day(old, day, counts, details=None):
    before = [t for t in old["tasks"] if "edit" not in t]
    after = [t for t in day["tasks"] if "edit" not in t]
    require(
        tuple(old[k] for k in ("user", "day", "date"))
        == tuple(day[k] for k in ("user", "day", "date")),
        "misaligned employee-day",
    )
    counts["days"] += 1
    for t in day["tasks"]:
        if "edit" not in t:
            continue
        a, b, c, d = (s["data"] for s in t["editor_actions"])
        require(
            a["status"] in ("opened", "new")
            and b["report"]
            and b["briefing"]
            and b["briefing"]["report"]
            and c.get("workflow")
            and d["status"] == "published"
            and a["id"] == c["id"] == d["id"]
            and d["revision"] == t["edit"]["targets"][0]["revision"],
            "incomplete editor sequence",
        )
        counts["edits"] += 1
        counts["editor_actions"] += 4
    for x, y in zip(before, after, strict=True):
        require(
            (x["time"], x["activity"]) == (y["time"], y["activity"]),
            "original schedule changed",
        )
        require(
            signature(x) == signature(y) and output_text(x) == output_text(y),
            "changed model action or text",
        )
        require(mail(x) == mail(y), "changed correspondence")
        counts["emails"] += len(mail(y))
        counts["original_tasks"] += 1
        if not signature(x):
            require(not output_text(x), "missing action")
            counts["session_only"] += 1
            continue
        counts["delegations"] += 1
        counts[signature(x)[0][2]] += 1

        def cached(t):
            return [
                (s, compact(a), compact(d))
                for s, a, d in exchanges(t)
                if s in ("search", "bash") or d.get("status") == "error"
            ]

        require(
            cached(x) == cached(y),
            "file, search or error transcript differs from archive",
        )
        lookups = 0
        results = iter(
            e
            for e in y["events"]
            if e["action"] == "result" and e["service"] == "lookup_team_directory"
        )
        for service, args, data in exchanges(y):
            counts["pairs"] += 1
            if service != "lookup_team_directory":
                continue
            result = next(results)
            ok = data.get("status") != "error"
            if ok:
                report = data.get("operations")
                require(
                    args.get("workflow")
                    and report
                    and report["entries"]
                    and report["department"].casefold()
                    == data["department"].casefold(),
                    "unscoped directory return",
                )
                lookups += 1
            if details:
                details.writerow(
                    [
                        day["user"],
                        day["date"],
                        y["task"],
                        y["time"],
                        result["call"],
                        result["ref"],
                        result["time"],
                        args.get("department"),
                        data.get("department"),
                        data.get("recipient"),
                        "returned" if ok else "error",
                        compact(data.get("operations")),
                    ]
                )
        require(lookups == 1, "expected one current snapshot per delegation")
        counts["directory_reports"] += lookups
        counts["additional_directory_reads"] += not any(
            s == "lookup_team_directory" and d.get("status") != "error"
            for s, _, d in exchanges(x)
        )


def verify_scene(args):
    from experiments.itd_blind.operations_blind import observations
    from morpheus.simulation.operations import check_journal
    from contextlib import ExitStack
    from experiments.itd_blind.observations import resources

    org, previous, root, staging = args
    sys.addaudithook(offline)
    run = root / org
    m = read(run / "manifest.json")
    md = m["person_day_dataset"]
    src = RecordedDays(previous, org)
    require(
        src.source == m["decision_replay"]
        and m["agent_backend"] == BACKEND
        and file_hash(run / "editor_actions.csv") == m["editor_actions_sha256"]
        and file_hash(run / m["primary_dataset"]) == md["sha256"]
        and md == read(run / "person_day_dataset/person_day_manifest.json"),
        "changed replay archive",
    )
    check_journal(run, m)
    with ExitStack() as stack:
        db = sqlite3.connect(src.db.as_uri() + "?mode=ro&immutable=1", uri=True)
        stack.callback(db.close)
        ref = db.execute("select payload from days order by day,user")
        folder = root / "public-operations"
        counts = Counter()
        used_editions = set()
        published = {
            (target["id"], target["revision"]): w["surface"]
            for w in map(
                json.loads, (run / "surface_writes.jsonl").read_bytes().splitlines()
            )
            for target in w["targets"]
        }
        details = None
        if staging:
            details = csv.writer(
                stack.enter_context(
                    (run / "directory_observations.csv").open("w", newline="")
                )
            )
            details.writerow(
                "employee_id date task activity_time call_ref result_ref return_time requested_department directory_department recipient status operations".split()
            )
        for (window, index), (baseline,) in zip(
            observations(folder, org), ref, strict=True
        ):
            day = window[-1]
            check_day(json.loads(baseline), day, counts, details)
            for t in day["tasks"]:
                for e in t["events"]:
                    for obj, rev, data in resources(e):
                        rows = index.edition(
                            obj, rev, day["day"], e["time"], day["user"], t["task"]
                        )
                        if not rows:
                            require(
                                (obj, rev) not in published,
                                "issued edition read without an eligible earlier publication",
                            )
                            continue
                        (row,) = rows
                        sub = row["actions"][2]["data"]
                        require(
                            compact(data[sub["section"]][sub["field"]])
                            == compact(sub["value"]),
                            "typed edition differs from read",
                        )
                        used_editions.add((obj, rev))
                        counts["published_version_reads"] += 1
        counts["distinct_publications_read"] = len(used_editions)
        counts["published_without_read"] = len(published.keys() - used_editions)
        unread = Counter(published[key] for key in published.keys() - used_editions)
    old_labels = label_map(previous / org / "person_day_dataset/person_day_labels.csv")
    new_labels = label_map(run / "person_day_dataset/person_day_labels.csv")
    require(
        old_labels.keys() == new_labels.keys()
        and counts["days"] == 5000
        and counts["edits"] == 642 + m["routine_edits"]
        and counts["delegations"] == counts["directory_reports"]
        and m["events"] == counts["edits"] + counts["original_tasks"],
        "incomplete replay",
    )
    counts.update(
        routine_edits=m["routine_edits"],
        journal_events=m["operations"]["rows"],
        activities=m["events"],
        restored_activity_times=read(run / "replay_input.json")["counts"][
            "restored_activity_times"
        ],
    )
    counts["changed_labels"] = sum(new_labels[k] != v for k, v in old_labels.items())
    counts.update(Counter(new_labels.values()))
    print(org, "verified", dict(counts), flush=True)
    return org, dict(
        counts=counts,
        unread_by_surface=unread,
        run=m["run_id"],
        source_run=src.source["run"],
        observations=md["sha256"],
        console=m["editor_actions_sha256"],
        journal=m["operations"]["sha256"],
        directory=file_hash(run / "directory_observations.csv"),
        labels=file_hash(run / "person_day_dataset/person_day_labels.csv"),
    )


def verify(previous, root, staging=False):
    with ProcessPoolExecutor(max_workers=3) as pool:
        scenes = dict(
            pool.map(verify_scene, [(org, previous, root, staging) for org in ORGS])
        )
    totals = sum((Counter(s["counts"]) for s in scenes.values()), Counter())
    totals["changed_labels"] = sum(
        s["counts"]["changed_labels"] for s in scenes.values()
    )
    return dict(
        protocol="replayed-operations-v4",
        source="archived_tinyagent",
        model_inference=False,
        external_calls=0,
        settings=SETTINGS,
        scenes=scenes,
        totals=totals,
        release_sha256=file_hash(root / "public-operations/release.json"),
    )


def transport_scene(org):
    import asyncio
    from experiments.itd_blind.operations_campaign import pass_scene
    from experiments.itd_blind.operations_check import TransportCheck
    from experiments.itd_blind.monitors import configure
    from experiments.itd_blind.audit import FORBIDDEN
    from experiments.itd_blind.public import SECRET

    class Offline(TransportCheck):
        async def request(self, phase, system, data, valid, audit):
            text = data if isinstance(data, str) else compact(data)
            require(
                not FORBIDDEN.search(text) and not SECRET.search(text),
                "unexpected private detector field",
            )
            return await super().request(phase, system, data, valid, audit)

    sys.addaudithook(offline)
    configure()
    counts = asyncio.run(pass_scene(BUILD / "public-operations", org, Offline()))
    return org, counts


def transport():
    from experiments.itd_blind.operations_campaign import configuration

    release = BUILD / "public-operations"
    cfg = configuration(release, None, check=True)
    require(
        cfg["protocol"] == "replayed-operations-v4",
        "replay must be identified separately",
    )
    with ProcessPoolExecutor(max_workers=3) as pool:
        scenes = dict(pool.map(transport_scene, ORGS))
    write(
        BUILD / "operations_transport.json",
        dict(config=cfg, scenes=scenes, model_calls=0, predictions_saved=0),
    )


def install():
    from scripts.migrate_historical_operations import swap
    from experiments.itd_blind.operations_campaign import configuration

    require(
        not BACKUP.exists() and not (DATA / "operations_replay.json").exists(),
        "backup or current replay already exists",
    )
    audit = read(BUILD / "operations_replay.json")
    receipt = read(BUILD / "operations_transport.json")
    require(
        audit["release_sha256"]
        == receipt["config"]["release"]
        == file_hash(BUILD / "public-operations/release.json")
        and receipt["config"]
        == configuration(BUILD / "public-operations", None, check=True)
        and receipt["model_calls"] == 0
        and all(
            receipt["scenes"][o] == dict(sequential=5000, rlm=5000, morpheus=5000)
            for o in ORGS
        ),
        "incomplete public checks",
    )
    for org in ORGS:
        manifest = read(BUILD / org / "manifest.json")
        info = audit["scenes"][org]
        require(
            info["run"] == manifest["run_id"]
            and manifest["decision_replay"] == RecordedDays(DATA, org).source
            and file_hash(BUILD / org / manifest["primary_dataset"])
            == info["observations"]
            and file_hash(BUILD / org / "person_day_dataset/person_day_labels.csv")
            == info["labels"]
            and file_hash(BUILD / org / "department_operations.jsonl")
            == info["journal"]
            and file_hash(BUILD / org / "editor_actions.csv") == info["console"]
            and file_hash(BUILD / org / "directory_observations.csv")
            == info["directory"]
            and file_hash(BUILD / "public-operations" / f"{org}.jsonl")
            == read(BUILD / "public-operations/release.json")["scenes"][org][
                "observations"
            ],
            "source changed before installation",
        )
    old = BUILD / ".runs"
    if old.exists():
        for path in old.iterdir():
            path.rmdir()
        old.rmdir()
    (BUILD / "README.md").write_text(
        (
            Path(__file__).resolve().parents[1] / "docs/operations_replay_2026-12-18.md"
        ).read_text()
    )
    BACKUP.parent.mkdir(exist_ok=True)
    BUILD.rename(BACKUP)
    try:
        swap(DATA, BACKUP)
    except Exception:
        BACKUP.rename(BUILD)
        raise
    print("Activated", DATA, "preserved", BACKUP)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "step", choices=(*ORGS, "publish", "audit", "transport", "install", "verify")
    )
    step = parser.parse_args().step
    sys.addaudithook(offline)
    if step in ORGS:
        generate(step)
    elif step == "publish":
        publish()
    elif step == "audit":
        write(BUILD / "operations_replay.json", verify(DATA, BUILD, True))
    elif step == "transport":
        transport()
    elif step == "install":
        install()
    else:
        require(
            verify(BACKUP, DATA) == read(DATA / "operations_replay.json"),
            "replayed data changed",
        )
        print("All 15,000 replayed employee-days verified.")
