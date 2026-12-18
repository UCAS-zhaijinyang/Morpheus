"""Test the behavior trial with fake local decisions and no trial captures or providers."""

import asyncio
from copy import deepcopy
from pathlib import Path
import socket

import pytest

from . import behavior_trial as trial


def _forbidden(*args, **kwargs):
    pytest.fail(
        "unexpected write, provider call, or early access to the baseline or labels"
    )


def test_missing_offline_trial_never_writes_or_reads_old_decisions(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(trial, "DATASET", "activity-actions-v3")
    monkeypatch.setattr(trial, "ROOT", tmp_path / "absent")
    monkeypatch.setattr(trial, "inputs", lambda _: {})
    monkeypatch.setattr(trial, "plan", lambda _: {"stub": True})
    for name in ("Gateway", "references", "replay_context", "sync"):
        monkeypatch.setattr(trial, name, _forbidden)
    monkeypatch.setattr(socket.socket, "connect", _forbidden)
    monkeypatch.setattr(Path, "mkdir", _forbidden)
    with pytest.raises(ValueError, match="missing or changed plan"):
        trial.execute()
    assert not trial.ROOT.exists()


def test_failed_verification_does_not_open_references(monkeypatch, tmp_path):
    monkeypatch.setattr(trial, "ROOT", tmp_path)
    monkeypatch.setattr(trial, "DATASET", "activity-actions-v3")
    monkeypatch.setattr(trial, "inputs", lambda _: {})
    monkeypatch.setattr(trial, "plan", lambda _: {})
    monkeypatch.setattr(trial, "frozen", lambda *args: None)
    for name in ("Gateway", "references", "replay_context"):
        monkeypatch.setattr(trial, name, _forbidden)

    async def incomplete(*args):
        return [], {"count": 0}, {}

    monkeypatch.setattr(trial, "capture", incomplete)
    with pytest.raises(ValueError, match="incomplete trial"):
        trial.execute()


def test_serial_resume_preserves_hard_ceiling_and_closes_on_first_error(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(trial, "BASE", tmp_path)
    monkeypatch.setattr(trial, "ROOT", tmp_path)
    (tmp_path / "requests.jsonl").write_text('{"budget_charge":210000}\n')
    events = []

    class Client:
        def __init__(self, folder, model, quota):
            assert folder == tmp_path and model == trial.MODEL
            assert quota.limit == quota.used == 210000
            self.quota = quota
            self.http = self

        async def aclose(self):
            events.append("closed")

    async def decide(client, db, window, method):
        events.append((db, method))
        client.quota.acquire({"messages": [], "max_tokens": 1})

    monkeypatch.setattr(trial, "Gateway", Client)
    monkeypatch.setattr(trial.run, "decide", decide)
    monkeypatch.setattr(trial, "sync", _forbidden)
    with pytest.raises(RuntimeError, match="Token allowance reached"):
        asyncio.run(trial.capture({"first": ("db1", []), "second": ("db2", [])}, True))
    assert events == [("db1", "morpheus"), "closed"]
    assert not (tmp_path / "predictions.json").exists()


def test_behavior_summary_keeps_mole_detection_only_and_preserves_source_reviews():
    old = dict(
        sequential=dict(score=0.2),
        rlm=dict(score=0.7),
        morpheus=dict(score=0.1, candidates=[]),
    )
    current = dict(
        old,
        morpheus=dict(
            score=0.8,
            candidates=[dict(employee="e")],
            review=dict(behavior=dict(assessments=["e"])),
            source_checks=[dict(disposition="supported")],
            queries=[["phase", "turn"]],
        ),
    )
    pairs = {"case": (old, current)}
    before = deepcopy(pairs)
    result = trial.cohort_summary(
        ["case"],
        {"case": (None, [dict(user="u", day=1)])},
        pairs,
        {"case": dict(gold=1, author="e")},
    )
    assert pairs == before
    assert result["methods"]["morpheus"]["joint_top1"] == 1
    assert result["previous_morpheus"]["joint_top1"] == 0
    for method in ("sequential", "rlm"):
        assert "joint_top1" not in result["methods"][method]
        assert "eligible" not in result["methods"][method]
    assert result["rows"][0]["behavior"] == current["morpheus"]["review"]["behavior"]
    assert result["rows"][0]["source_checks"] == current["morpheus"]["source_checks"]
