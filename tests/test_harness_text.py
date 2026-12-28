"""Official DeepSeek transport tests. No provider calls leave this process."""

import io
import json
from illustrated_agents import NativeTools, Response

import pytest

import morpheus.model.tinyagent as runtime
from morpheus.model.tinyagent import DeepSeekModel, run_agent


def test_text_generation_uses_official_endpoint_and_has_no_registered_tools(monkeypatch):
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
        return io.BytesIO(
            json.dumps(
                {"choices": [{"finish_reason": "stop", "message": {"content": "fixture reply"}}]}
            ).encode()
        )

    monkeypatch.setattr(runtime, "urlopen", respond)
    assert (
        run_agent("Report the receipt", "/goal is sample text", DeepSeekModel("deepseek-chat"))
        == "fixture reply"
    )


def test_gateway_origin_uses_openai_path_and_low_effort(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "http://192.168.21.240:3000")
    monkeypatch.setenv("DEEPSEEK_REASONING_EFFORT", "low")

    def respond(request, timeout):
        assert request.full_url == "http://192.168.21.240:3000/v1/chat/completions"
        body = json.loads(request.data)
        assert body["model"] == "deepseek-v4.1-flash"
        assert body["reasoning_effort"] == "low"
        assert body["thinking"] == {"type": "enabled"}
        return io.BytesIO(
            json.dumps(
                {"choices": [{"finish_reason": "stop", "message": {"content": "pong"}}]}
            ).encode()
        )

    monkeypatch.setattr(runtime, "urlopen", respond)
    assert run_agent("role", "ping", DeepSeekModel("deepseek-v4.1-flash")) == "pong"


def test_missing_key_fails_before_network(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "")
    monkeypatch.setattr(runtime, "urlopen", lambda *a, **kw: pytest.fail("unexpected network call"))
    with pytest.raises(RuntimeError, match="DEEPSEEK_API_KEY"):
        run_agent("role", "fixture", DeepSeekModel("deepseek-chat"))


def registry(calls):
    tools = NativeTools()

    def inspect_record(record: str):
        """Read a record chosen by the caller."""
        calls.append(record)
        return {"id": record, "status": None, "reviewed": False}

    tools.add_tool("inspect_record", inspect_record, inspect_record.__doc__)
    return tools


def native_call(call_id):
    return dict(
        id=call_id,
        type="function",
        function=dict(name="inspect_record", arguments=json.dumps({"record": call_id})),
    )


def test_no_tool_is_a_valid_decision_even_when_actions_are_available():
    calls, transcript, execution = [], [], {}

    class NoAction:
        def generate(self, messages, tools=None):
            assert tools and len(messages) == 2
            return Response(content="请先确认目标版本。")

    answer = run_agent(
        "请按需办理。",
        "查看资料。",
        NoAction(),
        tools=registry(calls),
        max_steps=3,
        finish_tool_batch=True,
        transcript=transcript,
        execution=execution,
    )
    assert answer == "请先确认目标版本。" and not calls and execution["calls"] == 0
    assert [row["role"] for row in transcript] == ["system", "user", "assistant"]


def test_parallel_tool_batch_observations_keep_ids_and_original_types():
    calls, transcript, execution = [], [], {}

    class Batch:
        def generate(self, messages, tools=None):
            observed = [m for m in messages if m["role"] == "tool"]
            if not observed:
                assert tools and not calls
                return Response(
                    tool_call=native_call("b"),
                    metadata={
                        "remaining": [native_call("a")],
                        "reasoning_content": "private fixture",
                    },
                )
            assert calls == ["b", "a"]
            assert [m["tool_call_id"] for m in observed] == calls
            assert [json.loads(m["content"]) for m in observed] == [
                {"id": i, "status": None, "reviewed": False} for i in calls
            ]
            batch = [m for m in messages if m["role"] == "assistant"]
            assert len(batch) == 1 and [c["id"] for c in batch[0]["tool_calls"]] == calls
            assert tools is None
            return Response(content="Two records reviewed.")

    result = run_agent(
        "Review records.",
        "Look up both records.",
        Batch(),
        tools=registry(calls),
        max_steps=2,
        finish_tool_batch=True,
        transcript=transcript,
        execution=execution,
    )
    assert result == "Two records reviewed." and "private fixture" not in json.dumps(transcript)
    assert execution["calls"] == 2 and execution["ending"] == "tool_budget"


def test_no_tool_runs_on_malformed_sibling_or_text_only_request():
    calls = []

    class BrokenBatch:
        def generate(self, messages, tools=None):
            return Response(tool_call=native_call("A"), metadata={"remaining": [native_call("A")]})

    with pytest.raises(ValueError, match="duplicate"):
        run_agent("Read.", "Review.", BrokenBatch(), tools=registry(calls), finish_tool_batch=True)
    with pytest.raises(ValueError, match="text-only"):
        run_agent("Read.", "Review.", BrokenBatch())
    assert calls == []


def test_budget_cannot_be_reopened_by_another_tool_request():
    calls = []

    class Loop:
        def generate(self, messages, tools=None):
            return Response(tool_call=native_call("x"))

    with pytest.raises(ValueError, match="text-only"):
        run_agent(
            "Review.", "Look.", Loop(), tools=registry(calls), max_steps=1, finish_tool_batch=True
        )
    assert calls == ["x"]


def test_oversize_batch_is_rejected_before_any_sibling_runs():
    calls = []

    class TooMany:
        def generate(self, messages, tools=None):
            return Response(tool_call=native_call("A"), metadata={"remaining": [native_call("B")]})

    with pytest.raises(ValueError, match="remaining tool budget"):
        run_agent(
            "Read.", "Check.", TooMany(), tools=registry(calls), max_steps=1, finish_tool_batch=True
        )
    assert calls == []


def test_model_can_act_on_an_observation_then_stop_without_spending_remaining_budget():
    calls = []

    class ReadThenDecide:
        def generate(self, messages, tools=None):
            assert tools
            seen = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
            if not seen:
                return Response(tool_call=native_call("first"))
            if len(seen) == 1 and not seen[0]["reviewed"]:
                return Response(tool_call=native_call("second"))
            return Response(content=f"{len(seen)} observations.")

    execution = {}
    result = run_agent(
        "Review.",
        "Check.",
        ReadThenDecide(),
        tools=registry(calls),
        max_steps=4,
        finish_tool_batch=True,
        execution=execution,
    )
    assert result == "2 observations." and calls == ["first", "second"]
    assert execution["ending"] == "model" and execution["calls"] == 2
