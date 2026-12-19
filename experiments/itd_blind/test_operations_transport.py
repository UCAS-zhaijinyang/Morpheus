"""Offline regression tests for the production projection, cache, and method boundaries."""

import asyncio
import json

import httpx
import pytest

from .gateway import Quota
from .indexed import audit_event
from .operations_mole import locator
from .operations_wire import NativeGateway, NativeReplay, expected_backend
from .public import compact


def test_actual_locator_preserves_offsets_when_tasks_interleave():
    day = dict(user="u", date="2026-11-26")
    task = dict(task=1, time="10:00")
    events = [audit_event(dict(day, date="2026-11-25"), task, 0)]
    items = [task] + [dict(task, ref=f"1.{i}", service="agent") for i in range(1, 8)]
    items.insert(3, dict(items[1], ref="2.1", task=2))
    events.extend(audit_event(day, r, i) for i, r in enumerate(items))
    assert locator(events, day["date"]) == "[1]T1 [2-3]1.1-1.2 [4]2.1 [5-9]1.3-1.7"


def _gateway(tmp_path, monkeypatch, replies):
    from . import gateway

    model = "deepseek-v4.1-flash"

    class Route:
        endpoint = "https://invalid.test/v1/chat/completions"

        def headers(self):
            return {}

    monkeypatch.setattr(gateway, "resolve", lambda *_: Route())
    seen = []

    def receive(request):
        seen.append(json.loads(request.content))
        backend, finish, content = replies.pop(0)
        return httpx.Response(
            200,
            json=dict(
                model=backend,
                choices=[dict(finish_reason=finish, message=dict(content=content))],
                usage=dict(total_tokens=27),
            ),
        )

    async def run():
        client = NativeGateway(tmp_path, model, Quota(70000))
        await client.http.aclose()
        client.http = httpx.AsyncClient(transport=httpx.MockTransport(receive))
        try:
            reply = await client.request(
                "enterprise.morpheus",
                "test",
                {"day": "d"},
                lambda r: r == {"score": 0.1},
                [],
            )
            assert reply == {"score": 0.1}
        finally:
            await client.http.aclose()

    return model, run, seen


def test_retry_truncation_and_replay_exact_backend_without_rebilling(
    tmp_path, monkeypatch
):
    backend = expected_backend("deepseek-v4.1-flash")
    replies = [(backend, "length", '{"score":0.1}'), (backend, "stop", '{"score":0.1}')]
    model, run, seen = _gateway(tmp_path, monkeypatch, replies)
    asyncio.run(run())
    asyncio.run(run())
    assert len(seen) == 2 and seen[1]["max_tokens"] > seen[0]["max_tokens"]
    assert all(r["reasoning_effort"] == "low" and r["model"] == model for r in seen)
    replay = NativeReplay(tmp_path, model)
    with pytest.raises(ValueError, match="unreplayed"):
        replay.complete()
    assert asyncio.run(
        replay.request("enterprise.morpheus", "test", {"day": "d"}, lambda r: True, [])
    ) == {"score": 0.1}
    replay.complete()
    raw = tmp_path / "responses.jsonl"
    item = json.loads(raw.read_text())
    item["result"] = {"score": 0.9}
    raw.write_text(compact(item) + "\n")
    with pytest.raises(ValueError, match="inconsistent"):
        NativeReplay(tmp_path, model)


def test_backend_change_is_fatal_and_retains_usage(tmp_path, monkeypatch):
    _, run, seen = _gateway(
        tmp_path, monkeypatch, [("another-model", "stop", '{"score":0.1}')]
    )
    with pytest.raises(RuntimeError, match="unregistered model"):
        asyncio.run(run())
    assert len(seen) == 1 and not (tmp_path / "responses.jsonl").exists()
    assert json.loads((tmp_path / "requests.jsonl").read_text())["budget_charge"] == 27
