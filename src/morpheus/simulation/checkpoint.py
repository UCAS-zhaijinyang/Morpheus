"""Verified end-of-day archives. A branch never needs its parent for offline replay."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

from . import metrics, restoration
from .snapshot import _meta, fingerprint, open_snapshot, schema
from .storage import digest, require, save_json, service_data, state


_CORE = {
    "origin/day0.sqlite3",
    "origin/config.json",
    "origin/company.json",
    "final.sqlite3",
    "results.json",
    "results.sha256",
    "verification.json",
    "progress.jsonl",
}


def boundary(db, events, tape):
    """This identifier is reproducible at the very same point in an offline replay."""
    restoration.check_links(db, tape)
    return dict(
        day=state(db)["day"],
        release=_meta(db, "harness_release"),
        database=fingerprint(db),
        schema=schema(db),
        trace=digest(events),
        operations=len(tape),
        tape=digest(tape),
        objects=restoration.inventory(db, events),
    )


def _files(folder, *, sealed):
    """Copy only allowlisted files. A sealed snapshot must have exactly this layout."""
    require(folder.is_dir() and not folder.is_symlink(), "invalid archive directory")
    for name in ("files", "origin"):
        path = folder / name
        require(path.is_dir() and not path.is_symlink(), "invalid archive subdirectory")
    paths = _CORE | {"files/" + p.name for p in (folder / "files").iterdir()}
    if sealed or (folder / "bulletins.json").exists():
        paths.add("bulletins.json")
    if sealed:
        require((folder / "snapshot.json").is_file(), "missing snapshot manifest")
        actual = {p.relative_to(folder).as_posix() for p in folder.rglob("*")}
        require(actual == paths | {"files", "origin", "snapshot.json"}, "snapshot file set differs")
        require(not (folder / "snapshot.json").is_symlink(), "invalid snapshot manifest")
    hashes = {}
    for name in sorted(paths):
        file = folder / name
        require(file.is_file() and not file.is_symlink(), "invalid archive member")
        hashes[name] = sha256(file.read_bytes()).hexdigest()
    return hashes


def check_backend(usage, model):
    """A provider alias is never evidence that the requested model produced a response."""
    if usage.get("test_double"):
        return
    require(usage["identity"]["agent_model"] == model, "configured model differs")
    if usage["identity"]["agent_provider"] == "modelflare":
        require(
            all(
                isinstance(r.get("backend"), str) and r["backend"].casefold() == model.casefold()
                for r in usage["requests"]
                if r["status"] == "ok"
            ),
            "reported model identity differs",
        )


def check_progress(folder, report):
    with (folder / "progress.jsonl").open(encoding="utf-8") as stream:
        rows = [json.loads(line) for line in stream]
    require(
        rows
        and [r["event"] for r in rows] == report["run"]["events"]
        and [item for r in rows for item in r["calls"]] == report["tape"],
        "incomplete event archive",
    )
    usage, timings = report["usage"], report["timings"]
    if report["options"].get("coordination"):
        cfg = json.loads((folder / "origin/config.json").read_bytes())
        check_backend(usage, cfg["simulation"]["model"])
    metrics.summary(timings, usage)
    ids = [r["request_id"] for r in timings["model"]]
    require(
        ids
        == list(range(1, len(ids) + 1))
        == sorted(r["request_id"] for r in report["tape"] if "request_id" in r),
        "incomplete request history",
    )
    if not usage.get("test_double"):
        require(
            usage["calls"] == rows[-1]["requests"] == len(ids)
            and ids == [r["request_id"] for r in usage["requests"]]
            and usage["reported_tokens"]
            == rows[-1]["tokens"]
            == sum(r.get("tokens") or 0 for r in usage["requests"])
            and usage["completed"] == sum(r["status"] == "ok" for r in usage["requests"])
            and usage["failed"] == sum(r["status"] == "failed" for r in usage["requests"])
            and usage["completed"] + usage["failed"] == len(ids),
            "incomplete provider history",
        )


def _manifest(folder, hashes):
    from . import normal

    report = normal.read_report(folder)
    config = json.loads((folder / "origin/config.json").read_bytes())
    require(config.get("operations", {}).get("portable"), "legacy runs support replay only")
    actual = normal.verify(folder)
    require(actual == json.loads((folder / "verification.json").read_bytes()), "wrong verification")
    check_progress(folder, report)
    with closing(open_snapshot(folder / "final.sqlite3")) as db:
        anchor = boundary(db, report["run"]["events"], report["tape"])
        require(anchor["day"] == report["options"]["days"], "partial simulation day")
        return dict(
            format="morpheus-day-1",
            initial=report["initial"],
            boundary=anchor,
            files=hashes,
            model=report["usage"].get("identity", "test_double"),
            participants=len(actual["metrics"]["delegates"]),
            days_available=config["simulation"]["days"] - anchor["day"],
        )


def verify(folder):
    folder = Path(folder)
    hashes = _files(folder, sealed=True)
    saved = json.loads((folder / "snapshot.json").read_bytes())
    require(hashes == saved.get("files"), "snapshot checksums differ")
    require(_manifest(folder, hashes) == saved, "snapshot manifest differs")
    return saved


def freeze(source, target):
    """Build and verify in a private staging directory, then publish once."""
    source, target = Path(source), Path(target)
    require(not target.resolve().is_relative_to(source.resolve()), "snapshot inside source")
    if target.exists() or target.is_symlink():
        raise FileExistsError(target)
    hashes = _files(source, sealed=False)
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent, prefix=".freeze-") as root:
        stage = Path(root) / "archive"
        (stage / "origin").mkdir(parents=True)
        (stage / "files").mkdir()
        for name in hashes:
            copyfile(source / name, stage / name)
        require(_files(stage, sealed=False) == hashes, "archive changed while freezing")
        if "bulletins.json" not in hashes:
            # Early portable runs recorded the digest only. Replay below rechecks it.
            save_json(stage / "bulletins.json", service_data()["bulletins"])
            hashes = _files(stage, sealed=False)
        manifest = _manifest(stage, hashes)
        save_json(stage / "snapshot.json", manifest)
        if target.exists() or target.is_symlink():
            raise FileExistsError(target)
        stage.rename(target)
    return manifest
