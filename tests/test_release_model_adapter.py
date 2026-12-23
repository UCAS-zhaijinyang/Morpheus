"""External chat transport compatibility. Never open a provider connection."""

import io
import json
from urllib.error import HTTPError, URLError

import pytest

from morpheus.enterprise.checkpoint import Tape
from morpheus.model import experiment, tinyagent

EXTRA = ("glm-5.4", "gemini-3.5-flash-lite", "kimi-k3", "deepseek-v4-flash", "gpt-6-luna")
MODEL = EXTRA[0]


@pytest.fixture(autouse=True)
def relay(monkeypatch, tmp_path):
    monkeypatch.setattr(experiment, "ROOT", tmp_path)
    monkeypatch.setenv("MODELFLARE_BASE_URL", "https://modelflare.dev")
    monkeypatch.setenv("MODELFLARE_API_KEY", "relay-fixture")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "internal-fixture")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "http://10.0.0.1:3000")
    monkeypatch.setattr(
        tinyagent, "urlopen", lambda *a, **kw: pytest.fail("Unexpected network call")
    )


def answer(calls=None, *, model=MODEL, text=None):
    message = {"role": "assistant", "content": text, "tool_calls": calls}
    choice = {"finish_reason": "tool_calls" if calls else "stop", "message": message}
    return {"model": model, "choices": [choice], "usage": {"total_tokens": 42}}


def call(uid, args="{}"):
    return {"id": uid, "function": {"name": "read_resource", "arguments": args}}


def fixture_response(payload):
    return io.BytesIO(json.dumps(payload).encode())


@pytest.mark.parametrize("model", EXTRA)
def test_external_routes_are_generation_only(model, monkeypatch):
    for role in ("monitor", "attribution", "sbs"):
        with pytest.raises(ValueError, match="Unregistered"):
            experiment.resolve(model, role)
    assert model in experiment.GENERATORS
    assert model not in experiment.EVALUATORS
    assert tinyagent.harness_text_provenance(model)["agent_provider"] == "modelflare"

    def respond(req, timeout):
        assert req.full_url == "https://modelflare.dev/v1/chat/completions"
        assert req.get_header("Authorization") == "Bearer relay-fixture"
        body = json.loads(req.data)
        assert body["model"] == model and body["reasoning_effort"] == "low"
        assert "thinking" not in body
        parts = [{"type": "text", "text": word} for word in ("Doc", "ument")]
        return fixture_response(answer(model=model.upper(), text=parts))

    monkeypatch.setattr(tinyagent, "urlopen", respond)
    result = tinyagent.DeepSeekModel(model).generate([])
    assert result.content == "Document"
    assert result.metadata == {"total_tokens": 42, "backend": model.upper()}


@pytest.mark.parametrize(
    "model",
    [
        "unknown-vendor",
        "unknownvendor",
        "qwen4-max",
        "kimi-k999",
        "glm-5.4-preview",
        "gpt-6.1-sol",
        "GLM-5.4",
    ],
)
@pytest.mark.parametrize("base", ["https://api.deepseek.com", "http://10.0.0.1:3000"])
def test_no_vendor_or_judge_falls_through_to_deepseek(model, base, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_BASE_URL", base)
    with pytest.raises(ValueError, match="Unregistered"):
        tinyagent.DeepSeekModel(model).generate([])


def test_ordered_calls_replay_without_credentials_or_private_reasoning(monkeypatch):
    original = [call("A", {"resource": "R1"}), call("B", '{"resource": "R2"}')]
    reply = answer(original)
    reply["choices"][0]["message"]["reasoning_content"] = "private-fixture"
    calls = []

    def respond(request, timeout):
        calls.append(1)
        return fixture_response(reply)

    monkeypatch.setattr(tinyagent, "urlopen", respond)
    stream = io.StringIO()
    model = tinyagent.DeepSeekModel(MODEL)
    messages = [{"role": "user", "content": "Review these files."}]
    tape = Tape.activity(stream, token_budget=200).begin("D0T0", model)
    result = tape.generate(messages)
    tape.finish()
    assert tape.tokens == 42
    both = [result.tool_call, *result.metadata["remaining"]]
    assert [s["id"] for s in both] == ["A", "B"]
    assert [json.loads(s["function"]["arguments"]) for s in both] == [
        {"resource": "R1"},
        {"resource": "R2"},
    ]
    assert all(s["type"] == "function" for s in both)
    assert "fixture" not in stream.getvalue()
    replay = Tape.activity(
        io.StringIO(), json.loads(stream.getvalue()), token_budget=200
    ).begin("D0T0", model)
    reused = replay.generate(messages)
    replay.finish()
    assert reused.tool_call == both[0] and reused.metadata["remaining"] == both[1:]
    assert calls == [1] and replay.tokens == tape.tokens


@pytest.mark.parametrize(
    "reply",
    [
        answer([call("A"), call("A")]),
        answer([call("A"), call("")]),
        answer([call("A"), call("B", "{")]),
        answer([call("A"), call("B", "[]")]),
        answer([call("A"), call("B", '{"number": NaN}')]),
        answer([call("A"), {"id": "B", "function": {}}]),
        answer([call("A")], model=None),
        answer(text="ok", model=None),
        answer([call("A")], model="glm-5.4-unknown"),
        answer(text=[{"type": "image_url"}]),
        {"error": {"message": "private-fixture"}},
        {"choices": []},
        {"choices": [{"message": {}, "finish_reason": "tool_calls"}]},
        {"choices": [{"message": {}, "finish_reason": "length"}]},
        dict(answer(text="ok"), usage={"total_tokens": True}),
    ],
)
def test_invalid_decision_rejected_as_a_whole(monkeypatch, reply):
    monkeypatch.setattr(
        tinyagent, "urlopen", lambda req, timeout: fixture_response(reply)
    )
    with pytest.raises(ValueError) as exc:
        tinyagent.DeepSeekModel(MODEL).generate([])
    assert "private-fixture" not in str(exc.value)


def test_invalid_json_does_not_leak_provider_text(monkeypatch):
    monkeypatch.setattr(
        tinyagent, "urlopen", lambda req, timeout: io.BytesIO(b"private-fixture")
    )
    with pytest.raises(ValueError, match="^Invalid model response JSON$"):
        tinyagent.DeepSeekModel(MODEL).generate([])


@pytest.mark.parametrize("errors", [(503, 503, 503), (503, None, None), (401,), (402,)])
def test_external_retries_share_one_limit(monkeypatch, errors):
    attempts = []
    sleeps = []

    def respond(req, timeout):
        code = errors[len(attempts)]
        attempts.append(req.data)
        if code is None:
            raise URLError("private-fixture")
        raise HTTPError(req.full_url, code, "private-fixture", {}, io.BytesIO())

    monkeypatch.setattr(tinyagent, "urlopen", respond)
    monkeypatch.setattr(tinyagent.time, "sleep", sleeps.append)
    with pytest.raises(RuntimeError) as exc:
        tinyagent.DeepSeekModel(MODEL).generate([])
    assert "private-fixture" not in str(exc.value)
    assert len(attempts) == len(errors) and len(set(attempts)) == 1
    assert sleeps == [1, 2][: len(errors) - 1]
