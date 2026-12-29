"""Start a live run from a verified company, or reconstruct it offline from receipts."""

from contextlib import closing
from hashlib import sha256
import json
from time import monotonic
from pathlib import Path
from tempfile import TemporaryDirectory

from . import company
from .assistant import CompanyModel
from .recording import Tape
from .runtime import Office, notice_lead, summarize
from morpheus.world import arrivals, ledger
from .services import services
from .snapshot import fingerprint, open_snapshot
from .storage import require, copy_db, save_json, digest, encode


def execute(db, files, options, tape, engine=None, observer=None):
    engineers = [
        r[0] for r in db.execute("SELECT uid FROM account WHERE service='Gitea' ORDER BY uid")
    ]
    with services(db, files, tape, engineers) as svc:
        events = Office(db, svc, tape, engine).run(**options, observer=observer)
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
    require(report.get("format") == "morpheus-6.3", "wrong archive version")
    return report


def verify(folder):
    folder = Path(folder)
    report = read_report(folder)
    initial = company.verify_company(folder / "origin")
    require(initial["sha256"] == report["initial"], "wrong initial state")
    tape = Tape(report["tape"])
    with closing(open_snapshot(folder / "final.sqlite3")) as final:
        require(fingerprint(final) == report["run"]["database"], "final database mismatch")
        check_files(final, folder / "files")
    with (
        TemporaryDirectory() as tmp,
        closing(open_snapshot(folder / "origin/day0.sqlite3")) as start,
        closing(copy_db(start)) as db,
    ):
        actual = execute(db, Path(tmp) / "files", report["options"], tape)
        check_files(db, Path(tmp) / "files")
        require(actual == report["run"] and tape.position == len(tape.entries), "trace mismatch")
    return dict(
        verified=True,
        trace=digest(actual["events"]),
        database=actual["database"],
        services=actual["services"],
        operations=tape.position,
        metrics=actual["metrics"],
    )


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
):
    source, folder = Path(source), Path(folder)
    initial = company.verify_company(source)
    cfg = json.loads((source / "config.json").read_bytes())
    s = cfg["simulation"]
    if env_file is not None:
        from dotenv import load_dotenv

        require(Path(env_file).is_file(), "missing model configuration")
        load_dotenv(env_file, override=False, interpolate=False)
    with closing(open_snapshot(source / "day0.sqlite3")) as original:
        names = [uid for (uid,) in original.execute("SELECT uid FROM staff ORDER BY uid")]
        options = dict(
            days=s["days"] if days is None else days,
            rounds=s["rounds_per_day"] if rounds is None else rounds,
            roster=names if roster is None else roster,
            workers=s.get("workers", 1) if workers is None else workers,
        )
        require(type(options["workers"]) is int and options["workers"] >= 1, "invalid worker count")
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
    engine = CompanyModel(s["model"])
    folder.mkdir(parents=True, exist_ok=False)
    require(company.create_company(folder / "origin", cfg) == initial, "unexpected rebuild")
    tape = Tape()
    started = monotonic()
    position = 0

    def progress(event):
        nonlocal position
        # Incremental evidence survives an interrupted service session. It is never used
        # to resume writes or as a substitute for the verified archive.
        usage = engine.usage()
        with (folder / "progress.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(
                encode(
                    dict(
                        event=event,
                        calls=tape.entries[position:],
                        seconds=round(monotonic() - started, 1),
                        requests=usage.get("calls"),
                        tokens=usage.get("reported_tokens"),
                    )
                )
                + "\n"
            )
        position = len(tape.entries)

    with (
        closing(open_snapshot(folder / "origin/day0.sqlite3")) as start,
        closing(copy_db(start, folder / "final.sqlite3")) as db,
    ):
        actual = execute(db, folder / "files", options, tape, engine, progress)
    save_json(
        folder / "results.json",
        dict(
            format="morpheus-6.3",
            initial=initial["sha256"],
            options=options,
            run=actual,
            tape=tape.entries,
            usage=engine.usage(),
            timings=dict(tape.timings, elapsed=tape.elapsed()),
        ),
    )
    (folder / "results.sha256").write_text(
        digest(json.loads((folder / "results.json").read_bytes())) + "\n"
    )
    verified = verify(folder)
    save_json(folder / "verification.json", verified)
    return verified
