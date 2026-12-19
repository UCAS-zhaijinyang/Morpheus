"""Use fake keys, local observations and in-memory HTTP transports only."""

import asyncio
import io
import json
import sys
from pathlib import Path

import httpx
import pytest

from src.morpheus.model import experiment as routes
from experiments.sbs import client as sbs
from .gateway import Quota
from .operations_wire import NativeGateway, NativeReplay, expected_backend

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from morpheus.model import tinyagent


@pytest.fixture(autouse=True)
def fake_keys(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "http://10.0.0.1:3000")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-private")
    monkeypatch.setenv("MODELFLARE_BASE_URL", "https://modelflare.dev/v1/")
    monkeypatch.setenv("MODELFLARE_API_KEY", "fixture-external")


def expected(model):
    if model in routes.ALTERNATIVES:
        return "https://modelflare.dev/v1/chat/completions", "Bearer fixture-external"
    return "http://10.0.0.1:3000/v1/chat/completions", "Bearer fixture-private"


@pytest.mark.parametrize("model", routes.EVALUATORS)
def test_generation_transport(model, monkeypatch):
    def respond(req, timeout):
        assert (req.full_url, req.get_header("Authorization")) == expected(model)
        data = json.loads(req.data)
        assert data["model"] == model and data["reasoning_effort"] == "low"
        assert ("thinking" in data) == (model == routes.PRIMARY)
        assert data["tools"] == [{"type": "function"}]
        body = {
            "model": model,
            "choices": [{"finish_reason": "stop", "message": {"content": "ok"}}],
        }
        return io.BytesIO(json.dumps(body).encode())

    monkeypatch.setattr(tinyagent, "urlopen", respond)
    assert (
        tinyagent.DeepSeekModel(model).generate([], [{"type": "function"}]).content
        == "ok"
    )
    assert tinyagent.harness_text_provenance(model)[
        "agent_provider"
    ] == routes.provider(model, "generation")


@pytest.mark.parametrize("model", routes.EVALUATORS)
def test_harness_route_cache_and_replay(model, tmp_path, monkeypatch):
    calls = []
    client = httpx.AsyncClient

    def reply(req):
        assert (str(req.url), req.headers["authorization"]) == expected(model)
        body = json.loads(req.content)
        assert body["model"] == model
        calls.append(body)
        return httpx.Response(
            200,
            json={
                "model": expected_backend(model),
                "choices": [
                    {"finish_reason": "stop", "message": {"content": '{"score":0.25}'}}
                ],
                "usage": {"total_tokens": 26},
            },
        )

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: client(transport=httpx.MockTransport(reply), **kw),
    )

    async def exercise():
        g = NativeGateway(tmp_path, model, Quota(100000))
        try:
            for phase in (
                "operations.indexed.sequential",
                "operations.indexed.rlm",
                "enterprise.morpheus",
            ):
                args = (phase, "fixed", {"index": 1}, lambda obj: "score" in obj, [])
                assert await g.request(*args) == {"score": 0.25}
                assert await g.request(*args) == {"score": 0.25}
                assert await NativeReplay(tmp_path, model).request(*args) == {
                    "score": 0.25
                }
            assert len(calls) == 3
        finally:
            await g.http.aclose()
        other = next(v for v in routes.EVALUATORS if v != model)
        with pytest.raises(ValueError, match="mixed requests"):
            NativeReplay(tmp_path, other)
        assert g.quota.used == 3 * 26
        for path in tmp_path.glob("*.jsonl"):
            assert "fixture-" not in path.read_text()

    asyncio.run(exercise())


def test_judges_are_internal_and_cache_is_bound_to_the_prompt():
    items = [{"item": "A", "events": [{"id": "E", "text": "example"}]}]
    keys = set()
    for judge in sbs.JUDGES:

        def respond(req):
            assert (str(req.url), req.headers["authorization"]) == expected(judge)
            data = json.loads(req.content)
            assert data["model"] == judge and data["reasoning_effort"] == "low"
            return httpx.Response(
                200, json={"choices": [{"message": {"content": '{"ratings":[]}'}}]}
            )

        result, _ = asyncio.run(
            sbs.request(judge, "P1", items, transport=httpx.MockTransport(respond))
        )
        assert result == {"ratings": []}
        keys.update(sbs.cache_key(judge, variant, items) for variant in ("P1", "P2"))
    assert len(keys) == 6


def test_no_cross_provider_fallback(monkeypatch):
    with pytest.raises(ValueError):
        routes.resolve(routes.PRIMARY, "sbs")
    with pytest.raises(ValueError):
        routes.resolve(sbs.JUDGES[0], "monitor")
    monkeypatch.setenv("MODELFLARE_API_KEY", "")
    with pytest.raises(ValueError, match="MODELFLARE_API_KEY"):
        routes.resolve(routes.ALTERNATIVES[0], "generation")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://modelflare.dev")
    with pytest.raises(ValueError, match="internal"):
        routes.resolve(sbs.JUDGES[0], "sbs")
