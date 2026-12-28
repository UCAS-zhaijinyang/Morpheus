"""Start a live run from a verified company, or reconstruct it offline from receipts."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from . import company
from .assistant import CompanyModel
from .recording import Tape
from .runtime import Office, summarize, validate_news
from .services import services
from .snapshot import fingerprint, open_snapshot
from .storage import require, copy_db, save_json, digest


def execute(db, files, options, tape, engine=None):
    engineers = [
        r[0] for r in db.execute("SELECT uid FROM account WHERE service='Gitea' ORDER BY uid")
    ]
    with services(db, files, tape, engineers) as svc:
        events = Office(db, svc, tape, engine).run(**options)
    return dict(events=events, metrics=summarize(db, events), database=fingerprint(db))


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


def verify(folder):
    folder = Path(folder)
    report = json.loads((folder / "results.json").read_bytes())
    require(
        digest(report) == (folder / "results.sha256").read_text().strip(),
        "archive checksum mismatch",
    )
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
        operations=tape.position,
        metrics=actual["metrics"],
    )


def run(source, folder, *, days=None, rounds=None, roster=None, news=None, env_file=None):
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
            news=[] if news is None else news,
        )
        n = options["roster"]
        require(
            n and len(n) == len(set(n)) and set(n) <= set(names), "unknown or duplicate employee"
        )
        require(
            1 <= options["days"] <= s["days"] and 1 <= options["rounds"] <= s["rounds_per_day"],
            "invalid horizon",
        )
        validate_news(original, options["news"], options["days"], options["rounds"])
    engine = CompanyModel(s["model"], max_calls=12 * len(n) * options["days"] * options["rounds"])
    folder.mkdir(parents=True, exist_ok=False)
    require(company.create_company(folder / "origin", cfg) == initial, "unexpected rebuild")
    tape = Tape()
    with (
        closing(open_snapshot(folder / "origin/day0.sqlite3")) as start,
        closing(copy_db(start, folder / "final.sqlite3")) as db,
    ):
        actual = execute(db, folder / "files", options, tape, engine)
    save_json(
        folder / "results.json",
        dict(
            initial=initial["sha256"],
            options=options,
            run=actual,
            tape=tape.entries,
            usage=engine.usage(),
        ),
    )
    (folder / "results.sha256").write_text(
        digest(json.loads((folder / "results.json").read_bytes())) + "\n"
    )
    verified = verify(folder)
    save_json(folder / "verification.json", verified)
    return verified
