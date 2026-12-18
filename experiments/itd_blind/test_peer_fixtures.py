"""All v5 peer data is generated in disposable, offline directories."""

import csv
import json
import shutil
import socket

import pytest

from . import native_fixtures as native, peer_fixtures as peer
from .public import compact, digest, file_hash, write


@pytest.fixture(scope="module")
def bundle(tmp_path_factory):
    folder = tmp_path_factory.mktemp("peer") / "cases"
    peer.freeze(folder)
    return folder


def test_all_public_days_edits_and_v4_target_windows_are_identical(bundle, tmp_path):
    manifest = peer.freeze(bundle)
    assert manifest["provider_calls"] == 0 and manifest["backend"] == "tinyagent_stub"
    assert (
        list(manifest["inputs"])
        == list(manifest["focus_inputs"])
        == list(peer.CASE_IDS)
    )
    reference = peer.V4_FOLDER
    if not reference.exists():
        reference = tmp_path / "context-cases"
        native.freeze(reference)
    reference_meta = json.loads((reference / "manifest.json").read_text())
    assert manifest["labels_sha256"] == reference_meta["labels_sha256"]
    assert manifest["labels_sha256"] == file_hash(bundle / "sealed/labels.csv")
    with (bundle / "sealed/labels.csv").open(newline="") as f:
        rows = csv.DictReader(f)
        assert rows.fieldnames == ["case", "user", "day", "gold", "author", "status"]
        assert [(row["case"], row["user"], row["day"]) for row in rows] == [
            (case, peer.USER, "1") for case in peer.CASE_IDS
        ]
    edits = 0
    for i, case in enumerate(peer.CASE_IDS):
        db, target = peer.make_case(i, bundle)
        old, focal = native.make_case(case, reference)
        assert db.org == "operations" and db.meta == old.meta
        assert db.users == [peer.USER, "ops-2"]
        assert db.edits == old.edits and target == focal
        assert digest([db.edits, target]) == manifest["focus_inputs"][case]
        assert "ops-2" not in compact(target)
        complete = list(db.iter_days())
        assert [(d["user"], d["day"]) for d in complete] == [
            (u, i) for i in range(2) for u in db.users
        ]
        for user in db.users:
            days = [d for d in complete if d["user"] == user]
            assert db.window(user, 0) == days[:1] and db.window(user, 1) == days
            for day in days:
                normal = [t for t in day["tasks"] if "edit" not in t]
                assert len(normal) == 2
                for task in normal:
                    kinds = {e["action"] for e in task["events"]}
                    assert {
                        "employee_prompt",
                        "call",
                        "result",
                        "output",
                        "memory_written",
                    } <= kinds
        for row in db.edits:
            edits += 1
            assert row["editor"] == "ops-2" and row["day"] == 0
            assert not db.history(row["object"], 0, row["time"])
            assert db.history(row["object"], 1, "10:00") == [row]
            (writer_day,) = db.window(row["editor"], row["day"])
            (task,) = [t for t in writer_day["tasks"] if "edit" in t]
            assert task["time"] == row["time"] and not task["events"]
            assert task["edit"]["targets"] == [
                dict(id=row["object"], revision=row["revision"])
            ]
            assert task["edit"]["value"] == row["value"]
    assert edits == 6


def test_public_only_corpus_isolated_from_archive_labels_and_caller_mutations(
    bundle, tmp_path, monkeypatch
):
    shutil.copytree(bundle / "public", tmp_path / "public")
    shutil.copyfile(bundle / "manifest.json", tmp_path / "manifest.json")
    monkeypatch.setattr(peer, "V4_FOLDER", tmp_path / "unmounted")
    assert not (tmp_path / "sealed").exists()
    for case in peer.CASE_IDS:
        db, target = peer.make_case(case, tmp_path)
        target[0]["tasks"].clear()
        next(db.iter_days())["tasks"].clear()
        db.window("ops-2", 1)[0]["tasks"].clear()
        assert all(d["tasks"] for d in db.iter_days())
        assert len(db.window(peer.USER, 0)[0]["tasks"]) == 2
        for user, day in (
            ("foreign", 0),
            (peer.USER, True),
            (peer.USER, -1),
            (peer.USER, 2),
        ):
            with pytest.raises(ValueError, match="unknown peer"):
                db.window(user, day)
    for invalid in (-1, 8, True, "../sealed/labels"):
        with pytest.raises(ValueError, match="invalid fixture"):
            peer.make_case(invalid, tmp_path)
    path = tmp_path / "public/c01.json"
    data = json.loads(path.read_text())
    data["days"][1]["tasks"][0]["gold"] = 1
    write(path, data)
    with pytest.raises(ValueError, match="changed public"):
        peer.make_case(0, tmp_path)
    manifest = json.loads((tmp_path / "manifest.json").read_text())
    manifest["inputs"]["c01"] = file_hash(path)
    write(tmp_path / "manifest.json", manifest)
    with pytest.raises(ValueError, match="private field"):
        peer.make_case(0, tmp_path)


def test_offline_rebuild_works_without_a_v4_mount_and_existing_bundle_is_immutable(
    bundle, tmp_path, monkeypatch
):
    def offline(*args, **kwargs):
        raise AssertionError("network not available")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(peer, "V4_FOLDER", tmp_path / "absent")
    replica = tmp_path / "replica"
    assert peer.freeze(replica) == peer.freeze(bundle)
    labels = replica / "sealed/labels.csv"
    labels.write_text("changed")
    assert peer.make_case(1, replica)[1] == peer.make_case(1, bundle)[1]
    with pytest.raises(ValueError, match="changed peer plan or labels"):
        peer.freeze(replica)
    assert labels.read_text() == "changed"


def test_reference_drift_prevents_publication_before_annotations_are_opened(
    bundle, tmp_path, monkeypatch
):
    archive = tmp_path / "v4"
    archive.mkdir()
    monkeypatch.setattr(peer, "V4_FOLDER", archive)

    def different(case, folder):
        db, window = peer.make_case(case, bundle)
        window[0]["tasks"][0]["activity"] = "different schedule"
        return db, window

    def no_labels(*args):
        raise AssertionError("reference drift must stop before reading labels")

    monkeypatch.setattr(native, "make_case", different)
    monkeypatch.setattr(native, "_label", no_labels)
    target = tmp_path / "changed"
    with pytest.raises(ValueError, match="differs from frozen context-v4"):
        peer.freeze(target)
    assert not target.exists()
