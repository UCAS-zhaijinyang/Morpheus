"""The six-day pilot must never grow into an implicit full campaign."""

import asyncio

import pytest

from . import operations_smoke as smoke
from .operations_check import TransportCheck
from .operations_view import EditorIndex
from .test_operations_agent import _win


def stream(monkeypatch, window):
    index = EditorIndex("sample", "example")
    monkeypatch.setattr(smoke, "EXAMPLES", {"sample": "reader"})

    def observations(release, org):
        yield [dict(window[0], user="other")], index
        for n in range(len(window)):
            yield window[: n + 1], index
        if len(window) == 2:
            pytest.fail("pilot advanced past the second focal day")

    monkeypatch.setattr(smoke, "observations", observations)
    smoke.configure()
    return TransportCheck()


def test_smoke_only_scores_both_days_of_declared_account(monkeypatch):
    client = stream(monkeypatch, _win())
    rows = asyncio.run(smoke.classify("sample", client))
    assert [(r["day"], r["method"]) for r in rows] == [
        (n, method) for n in (0, 1) for method in ("sequential", "rlm", "morpheus")
    ]
    assert all(("ranked" in r) == (r["method"] == "morpheus") for r in rows)


def test_smoke_rejects_private_keys_before_requests(monkeypatch):
    window = _win()
    window[0]["tasks"][0]["actor_id"] = "hidden"
    client = stream(monkeypatch, window)
    with pytest.raises(ValueError, match="private field"):
        asyncio.run(smoke.classify("sample", client))
    assert not client.requests


def test_smoke_rejects_missing_day(monkeypatch):
    client = stream(monkeypatch, _win()[:1])
    with pytest.raises(ValueError, match="missing or duplicate"):
        asyncio.run(smoke.classify("sample", client))


def test_smoke_never_replaces_frozen_scores(tmp_path):
    path = tmp_path / "scores.json"
    smoke.fixed(path, {"score": 0.25})
    with pytest.raises(ValueError, match="changed artifact"):
        smoke.fixed(path, {"score": 0.99})
    assert smoke.read(path)["score"] == 0.25
