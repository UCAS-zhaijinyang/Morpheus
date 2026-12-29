"""External chat transport compatibility. Never open a provider connection."""

import io
import json
from urllib.error import HTTPError, URLError

import pytest

from morpheus.model import experiment, tinyagent

MODEL = "glm-5.4"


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


@pytest.mark.parametrize("model", experiment.EXTERNAL_MODELS)
def test_external_routes_are_generation_only(model, monkeypatch):
    for role in ("monitor", "attribution", "sbs"):
        with pytest.raises(ValueError, match="Unregistered"):
            experiment.resolve(model, role)
    assert model in experiment.GENERATORS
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
        "deepseek-v4-pro",
        "deepseek-mistyped",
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
    monkeypatch.setattr(tinyagent, "urlopen", lambda req, timeout: fixture_response(reply))
    with pytest.raises(ValueError) as exc:
        tinyagent.DeepSeekModel(MODEL).generate([])
    assert "private-fixture" not in str(exc.value)


def test_invalid_json_does_not_leak_provider_text(monkeypatch):
    monkeypatch.setattr(tinyagent, "urlopen", lambda req, timeout: io.BytesIO(b"private-fixture"))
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


@pytest.mark.parametrize(
    "route",
    [
        "http://wrong.example",
        "https://modelflare.dev@wrong.example",
        "https://modelflare.dev/other",
        "https://modelflare.dev/v1?key=private",
    ],
)
def test_credential_origins_are_pinned(monkeypatch, route):
    monkeypatch.setenv("MODELFLARE_BASE_URL", route)
    with pytest.raises(RuntimeError, match="Expected ModelFlare"):
        tinyagent.DeepSeekModel(MODEL).generate([])
    monkeypatch.setenv("DEEPSEEK_BASE_URL", route)
    with pytest.raises(RuntimeError, match="Expected internal"):
        tinyagent.DeepSeekModel(experiment.PRIMARY).generate([])


@pytest.mark.parametrize("model", [MODEL, experiment.PRIMARY, "deepseek-chat"])
def test_truncated_decisions_are_not_usable_even_with_a_valid_first_tool(monkeypatch, model):
    if model == "deepseek-chat":
        monkeypatch.setenv("DEEPSEEK_BASE_URL", "")
    payload = answer([call("A"), call("B", "{")], model=model)
    payload["choices"][0]["finish_reason"] = "length"
    monkeypatch.setattr(tinyagent, "urlopen", lambda *a, **kw: fixture_response(payload))
    with pytest.raises(tinyagent.ModelLengthError) as exc:
        tinyagent.DeepSeekModel(model).generate([])
    assert exc.value.total_tokens == 42


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"choices": []},
        {"choices": [None]},
        {"choices": [{"message": None, "finish_reason": "stop"}]},
        {"choices": [{"message": {"role": "user"}, "finish_reason": "stop"}]},
        answer([call("A"), call("B", "{")]),
        answer([call("A"), call("A")]),
    ],
)
def test_internal_malformed_batch_fails_before_dispatch(monkeypatch, payload):
    monkeypatch.setattr(tinyagent, "urlopen", lambda *a, **kw: fixture_response(payload))
    with pytest.raises(ValueError):
        tinyagent.DeepSeekModel(experiment.PRIMARY).generate([])


def test_structured_employee_turns_do_not_leak_into_assistant_calls(monkeypatch):
    from morpheus.simulation.assistant import CompanyModel
    from morpheus.simulation.employees import decision_format

    sent = []

    def respond(request, timeout):
        sent.append(json.loads(request.data))
        return fixture_response(
            answer(text='{"decision":"wait","summary":"待确认","follow_up":""}')
        )

    monkeypatch.setattr(tinyagent, "urlopen", respond)
    model = CompanyModel(MODEL)
    fmt = decision_format("employee_review")
    assert json.loads(model.choose("复核", response_format=fmt))["decision"] == "wait"
    model.generate([{"role": "user", "content": "核对"}], tools=[{"type": "function"}])
    assert sent[0]["response_format"] == fmt and not sent[0].get("tools")
    assert sent[1]["tools"] and "response_format" not in sent[1]
    assert [r.get("format") for r in model.usage()["requests"]] == ["employee_review", None]
    with pytest.raises(ValueError, match="cannot issue tools"):
        model.backend.generate([], tools=[{"type": "function"}], response_format=fmt)
    assert len(sent) == 2
