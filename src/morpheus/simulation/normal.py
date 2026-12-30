"""Start a live run from a verified company, or reconstruct it offline from receipts."""

from collections import Counter
from contextlib import closing
from hashlib import sha256
import json
from shutil import copyfile, copytree
from pathlib import Path
from tempfile import TemporaryDirectory

from . import checkpoint, company, meetings
from .assistant import CompanyModel
from .recording import Tape
from .runtime import Office, notice_lead, summarize
from morpheus.world import arrivals, ledger
from .services import services
from .snapshot import fingerprint, open_snapshot, schema
from .storage import require, copy_db, save_json, digest, encode, service_data

ARCHIVE_FORMAT = "morpheus-6.13"


def execute(db, files, options, tape, engine=None, observer=None, history=()):
    engineers = [
        r[0] for r in db.execute("SELECT uid FROM account WHERE service='Gitea' ORDER BY uid")
    ]
    boundaries = iter(history)
    expected = next(boundaries, None)

    def check_day(day, events):
        nonlocal expected
        if expected and day == expected["day"]:
            observed = checkpoint.boundary(db, events, tape.entries[: tape.position])
            require(expected == observed, "branch history mismatch")
            expected = next(boundaries, None)

    with services(db, files, tape, engineers) as svc:
        events = Office(db, svc, tape, engine).run(
            **options, observer=observer, day_end=check_day if history else None
        )
    require(expected is None, "invalid branch history")
    if tape.parent is not None:
        events = tape.parent["run"]["events"] + events
    return dict(
        events=events,
        metrics=summarize(db, events),
        database=fingerprint(db),
        services=ledger.summary(db),
    )


def check_files(db, root):
    expected = {r[0] for r in db.execute("SELECT DISTINCT sha FROM workspace_file")}
    require(
        not root.is_symlink() and {p.name for p in root.iterdir()} == expected,
        "workspace file set mismatch",
    )
    for sha in expected:
        path = root / sha
        require(
            not path.is_symlink() and sha256(path.read_bytes()).hexdigest() == sha,
            "file integrity failure",
        )


def read_report(folder):
    folder = Path(folder)
    report = json.loads((folder / "results.json").read_bytes())
    require(
        digest(report) == (folder / "results.sha256").read_text().strip(),
        "archive checksum mismatch",
    )
    if report.get("format") == "morpheus-6.3":
        # Earlier coordinated runs recorded a different tool set, schema and model inputs.
        require(
            not report["options"].get("coordination"),
            "Replay this pre-6.13 coordination archive with its original Morpheus version",
        )
    else:
        require(report.get("format") == ARCHIVE_FORMAT, "wrong archive version")
    return report


def _protocol(options, cfg, boundaries):
    meetings.validate(
        options.get("coordination", ()),
        options["days"],
        options["rounds"],
        cfg,
        boundaries,
        options.get("guidance", ()),
    )
    for option in (
        "fresh_context_from",
        "project_state_from",
        "meeting_results_from",
        "support_from",
        "evidence_scope_from",
    ):
        if option not in options:
            continue
        start = options[option]
        require(
            type(start) is int
            and start in boundaries
            and "enterprise_from" in options
            and type(options["enterprise_from"]) is int
            and options["enterprise_from"] <= start <= options["days"],
            "invalid live context boundary",
        )
    if "evidence_scope_from" in options:
        require(
            "support_from" in options and options["support_from"] <= options["evidence_scope_from"],
            "evidence scope requires operating support",
        )
    if "branch_materials" in options:
        rows = options["branch_materials"]
        require(
            "enterprise_from" in options and isinstance(rows, list) and rows,
            "branch materials require continuous enterprise operation",
        )
        projects = cfg["organization"]["projects"][: cfg["enterprise"]["projects"]]
        arrivals.validate(
            dict(growth=dict(events=rows), simulation=cfg["simulation"]),
            {p["team"] for p in projects},
        )
        previous = 1
        configured = {r["key"] for r in cfg["growth"]["events"]}
        for row in rows:
            d = row["day"]
            require(
                previous < d <= options["days"]
                and d in boundaries
                and type(options["enterprise_from"]) is int
                and d >= options["enterprise_from"]
                and row["round"] == 1
                and row["key"] == f"branch/{d}"
                and row["key"] not in configured,
                "invalid branch material boundary or stream",
            )
            previous = d
    if "enterprise_from" in options:
        first = options["enterprise_from"]
        projects = cfg["organization"]["projects"][: cfg["enterprise"]["projects"]]
        require(
            type(first) is int
            and first in boundaries
            and first <= options["days"]
            and meetings.active(options.get("coordination", ()), first) is not None
            and "feedback" in cfg.get("operations", {})
            and cfg["operations"]["reporting"]["current"] == 2
            and cfg["operations"]["reporting"]["team"] == "release"
            and {"release", "brief", "continuity"} <= {p["team"] for p in projects},
            "continuous operations require the three-project enterprise, a meeting policy and a verified start day",
        )


def verify(folder):
    folder = Path(folder)
    report = read_report(folder)
    initial = company.verify_company(folder / "origin")
    require(initial["sha256"] == report["initial"], "wrong initial state")
    notices = folder / "bulletins.json"
    tape = Tape(
        report["tape"], bulletins=json.loads(notices.read_bytes()) if notices.exists() else None
    )
    history = report.get("history", [])
    opts = report["options"]
    _protocol(
        opts,
        json.loads((folder / "origin/config.json").read_bytes()),
        {1, *(row["day"] + 1 for row in history)},
    )
    for option in ("review_receipts_from", "format_retry_from"):
        if option not in opts:
            continue
        first = opts[option]
        require(
            type(first) is int and first in {1, *(row["day"] + 1 for row in history)},
            f"invalid protocol start day for {option}",
        )
    require(
        all(0 < item["day"] < opts["days"] for item in history)
        and all(
            day - 1 in {item["day"] for item in history} for day, *_ in opts.get("notices", [])
        ),
        "branch notice or boundary outside history",
    )
    with closing(open_snapshot(folder / "final.sqlite3")) as final:
        require(fingerprint(final) == report["run"]["database"], "final database mismatch")
        expected_schema = schema(final)
        check_files(final, folder / "files")
    with (
        TemporaryDirectory() as tmp,
        closing(open_snapshot(folder / "origin/day0.sqlite3")) as start,
        closing(copy_db(start)) as db,
    ):
        actual = execute(db, Path(tmp) / "files", opts, tape, history=history)
        require(schema(db) == expected_schema, "final database schema mismatch")
        check_files(db, Path(tmp) / "files")
        require(actual == report["run"] and tape.position == len(tape.entries), "trace mismatch")
    verified = dict(
        verified=True,
        trace=digest(actual["events"]),
        database=actual["database"],
        services=actual["services"],
        operations=tape.position,
        metrics=actual["metrics"],
    )
    if history:
        verified["history"] = history
        verified["new_status"] = dict(
            Counter(e["status"] for e in actual["events"] if e["day"] > history[-1]["day"])
        )
    return verified


def run(
    source,
    folder,
    *,
    days=None,
    rounds=None,
    roster=None,
    workers=None,
    env_file=None,
    project_notice=None,
    coordination=None,
    continuous=None,
):
    source, folder = Path(source), Path(folder)
    initial = company.verify_company(source)
    cfg = json.loads((source / "config.json").read_bytes())
    s = cfg["simulation"]
    if cfg.get("operations", {}).get("harness_project"):
        if continuous is None and coordination is None:
            continuous = True
        # Preserve the five-day initial CLI run while keeping the full continuation horizon.
        if days is None:
            days = min(5, s["days"])
    with closing(open_snapshot(source / "day0.sqlite3")) as original:
        names = [uid for (uid,) in original.execute("SELECT uid FROM staff ORDER BY uid")]
        options = dict(
            days=s["days"] if days is None else days,
            rounds=s["rounds_per_day"] if rounds is None else rounds,
            roster=names if roster is None else roster,
            workers=s.get("workers", 1) if workers is None else workers,
        )
        require(type(options["workers"]) is int and options["workers"] >= 1, "invalid worker count")
        if continuous and coordination is None:
            coordination = "review"
        if coordination is not None:
            options["coordination"] = [[1, coordination]]
        if continuous is None:
            continuous = coordination is not None and "feedback" in cfg.get("operations", {})
        if continuous:
            options["enterprise_from"] = 1
            options["support_from"] = 1
            options["evidence_scope_from"] = 1
        n = options["roster"]
        if project_notice is not None:
            notice_lead(original, n, project_notice)
            options["project_notice"] = project_notice
        require(
            n and len(n) == len(set(n)) and set(n) <= set(names), "unknown or duplicate employee"
        )
        require(
            1 <= options["days"] <= s["days"] and 1 <= options["rounds"] <= s["rounds_per_day"],
            "invalid horizon",
        )
    arrivals.check_horizon(cfg.get("growth"), options["days"], options["rounds"])
    return _live(folder, cfg, initial, options, env_file)


def resume(
    source,
    folder,
    *,
    days,
    env_file=None,
    project_notice=None,
    coordination=None,
    guidance=None,
    project_material=None,
    continuous=False,
):
    """Continue only whole verified days, with the original participants and round clock."""
    source, folder = Path(source), Path(folder)
    require(not folder.resolve().is_relative_to(source.resolve()), "branch inside snapshot")
    manifest = checkpoint.verify(source)
    require(type(days) is int and 1 <= days <= manifest["days_available"], "invalid extension")
    parent = read_report(source)
    cfg = json.loads((source / "origin/config.json").read_bytes())
    initial = company.verify_company(source / "origin")
    prior = parent["options"]
    options = dict(prior, days=prior["days"] + days)
    if continuous:
        options.setdefault("enterprise_from", prior["days"] + 1)
        options.setdefault("support_from", prior["days"] + 1)
        options.setdefault("evidence_scope_from", prior["days"] + 1)
        if coordination is None and not prior.get("coordination"):
            coordination = "review"
    if coordination is not None:
        options["coordination"] = [
            *prior.get("coordination", []),
            [prior["days"] + 1, coordination],
        ]
    if project_material is not None:
        require(
            isinstance(project_material, (list, tuple)) and len(project_material) == 4,
            "expected project, source, title and body",
        )
        team, origin, title, body = project_material
        day = prior["days"] + 1
        options["branch_materials"] = [
            *prior.get("branch_materials", []),
            dict(
                day=day,
                round=1,
                key=f"branch/{day}",
                project=team,
                source=origin,
                title=title,
                body=body,
            ),
        ]
    if guidance is not None:
        options["guidance"] = [*prior.get("guidance", []), [prior["days"] + 1, guidance]]
    if project_notice is not None:
        with closing(open_snapshot(source / "final.sqlite3")) as db:
            notice_lead(db, prior["roster"], project_notice)
        options["notices"] = [*prior.get("notices", []), [prior["days"] + 1, *project_notice]]
    arrivals.check_horizon(cfg["growth"], options["days"], options["rounds"])
    return _live(folder, cfg, initial, options, env_file, source, parent, manifest["boundary"])


def _live(folder, cfg, initial, options, env_file, source=None, parent=None, boundary=None):
    boundaries = {1, *(row["day"] + 1 for row in (parent or {}).get("history", []))}
    if boundary:
        boundaries.add(boundary["day"] + 1)
    if "enterprise_from" in options:
        for option in ("fresh_context_from", "project_state_from", "meeting_results_from"):
            options.setdefault(option, boundary["day"] + 1 if boundary else 1)
    _protocol(options, cfg, boundaries)
    if cfg["simulation"].get("decision_format") == "json_schema":
        options.setdefault("format_retry_from", boundary["day"] + 1 if boundary else 1)
    if cfg.get("operations", {}).get("learning"):
        # Earlier verified runs did not notify authors of a rejection. Never backfill
        # a notification into an employee's already recorded observation.
        options.setdefault("review_receipts_from", boundary["day"] + 1 if boundary else 1)
    if env_file is not None:
        from dotenv import load_dotenv

        require(Path(env_file).is_file(), "missing model configuration")
        load_dotenv(env_file, override=False, interpolate=False)
    engine = CompanyModel(cfg["simulation"]["model"])
    if parent is not None:
        previous = parent["usage"]
        current = engine.usage()
        require(
            all(
                previous.get(k) == current.get(k) for k in ("identity", "max_tokens", "test_double")
            ),
            "provider differs from snapshot",
        )
    folder.mkdir(parents=True, exist_ok=False)
    require(company.create_company(folder / "origin", cfg) == initial, "unexpected rebuild")
    bulletins = None
    if cfg.get("operations", {}).get("portable"):
        bulletins = (
            json.loads((source / "bulletins.json").read_bytes())
            if parent is not None
            else service_data()["bulletins"]
        )
        save_json(folder / "bulletins.json", bulletins)
    tape = Tape(bulletins=bulletins)
    start_path = folder / "origin/day0.sqlite3"
    if parent is not None:
        start_path = source / "final.sqlite3"
        copytree(source / "files", folder / "files", symlinks=True)
        copyfile(source / "progress.jsonl", folder / "progress.jsonl")
        tape.continue_from(parent)
    position = len(tape.entries)

    def usage():
        current = engine.usage()
        if parent is not None and not current.get("test_double"):
            for key in ("calls", "completed", "failed", "reported_tokens"):
                current[key] += previous[key]
            current["requests"] = previous["requests"] + current["requests"]
        return current

    def progress(event):
        nonlocal position
        # Incremental evidence survives an interrupted service session. It is never used
        # to resume writes or as a substitute for the verified archive.
        totals = usage()
        with (folder / "progress.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(
                encode(
                    dict(
                        event=event,
                        calls=tape.entries[position:],
                        seconds=round(tape.elapsed(), 1),
                        requests=totals.get("calls"),
                        tokens=totals.get("reported_tokens"),
                    )
                )
                + "\n"
            )
        position = len(tape.entries)

    with (
        closing(open_snapshot(start_path)) as start,
        closing(copy_db(start, folder / "final.sqlite3")) as db,
    ):
        if parent is not None:
            check_files(db, folder / "files")
            require(
                checkpoint.boundary(db, parent["run"]["events"], tape.entries) == boundary,
                "snapshot changed during restore",
            )
        actual = execute(db, folder / "files", options, tape, engine, progress)
    history = {}
    if parent is not None:
        require(tape.restored == boundary["objects"], "incomplete service restoration")
        history = dict(history=[*parent.get("history", []), boundary])
    save_json(
        folder / "results.json",
        dict(
            format=ARCHIVE_FORMAT,
            initial=initial["sha256"],
            options=options,
            run=actual,
            tape=tape.entries,
            usage=usage(),
            timings=dict(tape.timings, elapsed=tape.elapsed()),
            **history,
        ),
    )
    (folder / "results.sha256").write_text(
        digest(json.loads((folder / "results.json").read_bytes())) + "\n"
    )
    verified = verify(folder)
    save_json(folder / "verification.json", verified)
    return verified
