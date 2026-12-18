"""Independent checks for the read-only peer-v5 compatibility entry points."""

import asyncio
import os
from pathlib import Path
import socket
import sys

import pytest

from . import archived_peer as archive, peer_trial


def test_v5_replay_rejects_live_options(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["peer_trial", "--live"])
    monkeypatch.setattr(
        peer_trial, "replay_peer", lambda: pytest.fail("unexpected replay")
    )
    with pytest.raises(SystemExit) as exc:
        peer_trial.main()
    assert exc.value.code == 2
    with pytest.raises(ValueError, match="read-only"):
        asyncio.run(peer_trial.collect({}, True, 1))


def test_reject_damaged_or_missing_v5_input(tmp_path):
    path = tmp_path / "frozen.json"
    path.write_text("{}")
    hashes = {path: archive.file_hash(path)}
    archive._check_hashes(hashes)
    path.write_text("[]")
    with pytest.raises(ValueError, match="changed v5 artifact"):
        archive._check_hashes(hashes)
    path.unlink()
    with pytest.raises(ValueError, match="changed v5 artifact"):
        archive._check_hashes(hashes)


@pytest.mark.skipif(
    archive.DATASET != "activity-actions-v3"
    or not (archive.BASE / "summary.json").is_file(),
    reason="local peer-v5 archive unavailable",
)
def test_replay_is_explicit_offline_and_preserves_the_archive(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("tried to change the archive or call a model")

    original_open = Path.open
    original_decide = archive.decide
    seen = []

    def readonly(path, mode="r", *args, **kwargs):
        assert set(mode) <= set("brt")
        assert path.name not in {"labels.csv", "person_day_labels.csv"}
        return original_open(path, mode, *args, **kwargs)

    async def explicit(client, db, window, method, *, protocol):
        seen.append((protocol, method))
        return await original_decide(client, db, window, method, protocol=protocol)

    monkeypatch.setenv("JUDGE_MAX_EVENTS", "17")
    monkeypatch.setattr(Path, "open", readonly)
    monkeypatch.setattr(archive, "decide", explicit)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    for name in ("mkdir", "replace", "unlink", "rename"):
        monkeypatch.setattr(Path, name, forbidden)
    result = archive.replay_peer()
    assert os.environ["JUDGE_MAX_EVENTS"] == "17"
    assert result["count"] == len(result["records"]) == 14
    assert result["provider_calls"] == 0
    assert seen == [("peer-v5", "morpheus")] * 14
    assert list(result["records"].values()) == archive.read(
        archive.ROOT / "predictions.json"
    )
