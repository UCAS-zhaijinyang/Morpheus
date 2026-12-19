"""Official DeepSeek transport tests. No provider calls leave this process."""
import io
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import morpheus.model.tinyagent as runtime
from morpheus.model.tinyagent import run_text_prompt


def test_text_generation_uses_official_endpoint_and_has_no_registered_tools(monkeypatch):
    monkeypatch.setenv("MORPHEUS_HARNESS_STUB", "0")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture")
    monkeypatch.setenv("DEEPSEEK_MODEL", "configured-model")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "")
    monkeypatch.delenv("DEEPSEEK_REASONING_EFFORT", raising=False)
    def respond(request, timeout):
        assert request.full_url == "https://api.deepseek.com/chat/completions"
        sent = json.loads(request.data)
        assert sent["thinking"] == {"type": "enabled"}
        assert sent["reasoning_effort"] == "low"
        assert request.get_header("Authorization") == "Bearer fixture"
        body = json.loads(request.data)
        assert body["model"] == "deepseek-chat"
        assert "tools" not in body
        assert body["messages"][-1] == {"role": "user", "content": "/goal is sample text"}
        assert "Report the receipt" in body["messages"][0]["content"]
        return io.BytesIO(json.dumps({"choices": [{"finish_reason": "stop",
                               "message": {"content": "fixture reply"}}]}).encode())
    monkeypatch.setattr(runtime, "urlopen", respond)
    assert run_text_prompt("Report the receipt", "/goal is sample text", model="deepseek-chat") == "fixture reply"


def test_gateway_origin_uses_openai_path_and_low_effort(monkeypatch):
    monkeypatch.setenv("MORPHEUS_HARNESS_STUB", "0")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "http://192.168.21.240:3000")
    monkeypatch.setenv("DEEPSEEK_REASONING_EFFORT", "low")
    def respond(request, timeout):
        assert request.full_url == "http://192.168.21.240:3000/v1/chat/completions"
        body = json.loads(request.data)
        assert body["model"] == "deepseek-v4.1-flash"
        assert body["reasoning_effort"] == "low"
        assert body["thinking"] == {"type": "enabled"}
        return io.BytesIO(json.dumps({"choices": [{"finish_reason": "stop",
                               "message": {"content": "pong"}}]}).encode())
    monkeypatch.setattr(runtime, "urlopen", respond)
    assert run_text_prompt("role", "ping", model="deepseek-v4.1-flash") == "pong"


def test_missing_key_fails_before_network(monkeypatch):
    monkeypatch.setenv("MORPHEUS_HARNESS_STUB", "0")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "")
    monkeypatch.setattr(runtime, "urlopen", lambda *a, **kw: pytest.fail("unexpected network call"))
    with pytest.raises(RuntimeError, match="DEEPSEEK_API_KEY"):
        run_text_prompt("role", "fixture")
