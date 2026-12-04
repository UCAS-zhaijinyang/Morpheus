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
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://stale-gateway.invalid")
    def respond(request, timeout):
        assert request.full_url == "https://api.deepseek.com/chat/completions"
        assert request.get_header("Authorization") == "Bearer fixture"
        body = json.loads(request.data)
        assert body["model"] == "override"
        assert "tools" not in body
        assert body["messages"][-1] == {"role": "user", "content": "/goal is sample text"}
        assert "Report the receipt" in body["messages"][0]["content"]
        return io.BytesIO(json.dumps({"choices": [{"finish_reason": "stop",
                               "message": {"content": "fixture reply"}}]}).encode())
    monkeypatch.setattr(runtime, "urlopen", respond)
    assert run_text_prompt("Report the receipt", "/goal is sample text", model="override") == "fixture reply"


def test_missing_key_fails_before_network(monkeypatch):
    monkeypatch.setenv("MORPHEUS_HARNESS_STUB", "0")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.setattr(runtime, "urlopen", lambda *a, **kw: pytest.fail("unexpected network call"))
    with pytest.raises(RuntimeError, match="DEEPSEEK_API_KEY"):
        run_text_prompt("role", "fixture")
