"""Offline checks for terminal output-length events and their read-only reports."""

import json
from io import BytesIO, StringIO

import pytest
from illustrated_agents import Response

from morpheus.enterprise.checkpoint import Tape, fingerprint
from morpheus.model import experiment, tinyagent as ta

MODEL = "glm-5.3-flash"
MESSAGES = [{"role": "user", "content": "Review this file."}]
TOOLS = [{"type": "function", "function": {"name": "read_resource"}}]
REPORT = "The file was not confirmed. Review remains open."


def call(uid, args="{}"):
    return {
        "id": uid,
        "type": "function",
        "function": {"name": "read_resource", "arguments": args},
    }


def payload(text=REPORT, *, reason="stop", calls=None, tokens=23, generated=8):
    message = {"role": "assistant", "content": text, "tool_calls": calls}
    return {
        "model": MODEL,
        "choices": [{"finish_reason": reason, "message": message}],
        "usage": {"total_tokens": tokens, "completion_tokens": generated},
    }


def truncated():
    data = payload(
        "PRIVATE-PARTIAL", reason="length", calls=[call("first"), call("partial", "{")]
    )
    data["choices"][0]["message"]["reasoning_content"] = "PRIVATE-REASONING"
    return data


@pytest.fixture
def wire(monkeypatch, tmp_path):
    monkeypatch.setattr(experiment, "ROOT", tmp_path)
    monkeypatch.setenv("MODELFLARE_BASE_URL", "https://modelflare.dev")
    monkeypatch.setenv("MODELFLARE_API_KEY", "external-fixture")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "official-fixture")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "")
    requests, responses = [], []

    def respond(req, timeout):
        assert responses, "unexpected model request"
        requests.append(json.loads(req.data))
        return BytesIO(json.dumps(responses.pop(0)).encode())

    monkeypatch.setattr(ta, "urlopen", respond)
    return requests, responses


@pytest.mark.parametrize("model", [MODEL, "deepseek-chat"])
@pytest.mark.parametrize("cap", [32768, 86])
def test_truncated_tool_batch_never_enters_history_and_replays_exactly(
    wire, model, cap
):
    requests, responses = wire
    responses.extend([truncated(), payload()])
    actual = ta.DeepSeekModel(model, max_tokens=cap)

    def replay(saved=None):
        stream = StringIO()
        tape = Tape.activity(stream, saved, token_budget=100).begin("D0T0", actual)
        assistant = ta.SerialCalls(tape, tool_budget=20)
        answer = assistant.generate(MESSAGES, tools=TOOLS)
        tape.finish()
        assert answer.content == REPORT and not answer.tool_call
        assert not assistant.pending and assistant.calls == 0
        assert assistant.ending == "output_length" and assistant.length_limited
        assert assistant.report_retries == 1 and tape.tokens == 46
        assert "PRIVATE-" not in stream.getvalue() + json.dumps(assistant.history)
        assert tape.calls[0] == {
            "key": fingerprint([MESSAGES, TOOLS, {"max_tokens": cap}]),
            "finish_reason": "length",
            "tokens": 23,
        }
        return json.loads(stream.getvalue())

    row = replay()
    assert replay(row) == row
    assert len(requests) == 2
    assert requests[0]["tools"] == TOOLS and requests[0]["max_tokens"] == cap
    assert "tools" not in requests[1]
    assert requests[1]["max_tokens"] == min(cap, ta.SerialCalls.SHORT_REPORT_TOKENS)
    assert "two short sentences" in requests[1]["messages"][-1]["content"]
    assert "PRIVATE-" not in json.dumps(requests)
    assert actual.max_tokens == cap


@pytest.mark.parametrize(
    "bad",
    [
        truncated(),
        payload(""),
        payload("<tool_call>"),
        payload("PRIVATE-FAILED", reason="tool_calls", calls=[call("bad")]),
        payload("PRIVATE-FAILED", generated=1025, tokens=1035),
    ],
)
def test_length_repair_is_once_only_and_never_dispatches_a_tool(wire, bad):
    requests, responses = wire
    responses.extend([truncated(), bad])
    assistant = ta.SerialCalls(ta.DeepSeekModel(MODEL), tool_budget=20)
    with pytest.raises((RuntimeError, ValueError)) as error:
        assistant.generate(MESSAGES, tools=TOOLS)
    assert "PRIVATE-" not in str(error.value)
    assert len(requests) == 2 and "tools" not in requests[1]
    assert (
        assistant.report_retries == 1 and assistant.calls == 0 and not assistant.pending
    )
    assert "PRIVATE-" not in json.dumps(assistant.history)


def test_projection_and_terminal_length_handling_also_apply_to_report_repair(wire):
    requests, responses = wire
    responses.extend([payload(""), truncated(), payload()])
    projected = []

    def project(messages, *, final=False):
        projected.append(final)
        return [
            {"role": "system", "content": "compact" if final else "regular"},
            *messages,
        ]

    report, transcript = {}, []
    answer = ta.run_agent(
        "Report only.",
        "What changed?",
        ta.DeepSeekModel(MODEL),
        max_steps=2,
        finish_tool_batch=True,
        project_history=project,
        execution=report,
        transcript=transcript,
    )
    assert answer == REPORT
    assert report["length_limited"] and report["report_retries"] == 2
    assert projected == [False, False, True]
    assert [req["messages"][0]["content"] for req in requests] == [
        "regular",
        "regular",
        "compact",
    ]
    assert all("tools" not in req for req in requests[1:])
    assert not any(row["content"] in {"regular", "compact"} for row in transcript)
    assert "PRIVATE-" not in json.dumps(transcript)


def test_truncation_on_forced_report_preserves_original_budget_reason(wire):
    requests, responses = wire
    responses.extend(
        [payload("", reason="tool_calls", calls=[call("only")]), truncated(), payload()]
    )
    assistant = ta.SerialCalls(ta.DeepSeekModel(MODEL), tool_budget=1)
    decision = assistant.generate(MESSAGES, tools=TOOLS)
    observed = [
        *MESSAGES,
        {"role": "assistant", "tool_calls": [decision.tool_call]},
        {"role": "tool", "tool_call_id": "only", "content": "unavailable"},
    ]
    report = assistant.generate(observed, tools=TOOLS)
    assert report.content == REPORT
    assert assistant.ending == "tool_budget" and assistant.length_limited
    assert assistant.calls == 1 and assistant.report_retries == 1
    assert len(requests) == 3 and all("tools" not in req for req in requests[1:])
    assert requests[-1]["messages"][2] == observed[2]


def test_truncation_does_not_repair_unbounded_text_or_accept_a_wrong_route(wire):
    requests, responses = wire
    responses.extend([truncated(), dict(truncated(), model="other")])
    with pytest.raises(ta.ModelLengthError):
        ta.SerialCalls(ta.DeepSeekModel(MODEL)).generate(MESSAGES)
    with pytest.raises(ValueError, match="identity"):
        ta.SerialCalls(ta.DeepSeekModel(MODEL), tool_budget=20).generate(MESSAGES)
    assert len(requests) == 2


def test_length_marker_needs_real_usage_for_a_budget_and_binds_the_recovery_limit(wire):
    requests, responses = wire
    data = truncated()
    del data["usage"]
    responses.append(data)
    provider = ta.DeepSeekModel(MODEL)
    tape = Tape.activity(StringIO(), token_budget=100).begin("D0T0", provider)
    with pytest.raises(ValueError, match="valid usage"):
        ta.SerialCalls(tape, tool_budget=2).generate(MESSAGES, tools=TOOLS)
    assert len(requests) == 1 and not tape.calls

    responses.extend([truncated(), payload()])
    stream = StringIO()
    tape = Tape.activity(stream).begin("D0T0", provider)
    ta.SerialCalls(tape, tool_budget=2).generate(MESSAGES, tools=TOOLS)
    tape.finish()
    replay = Tape.activity(StringIO(), json.loads(stream.getvalue())).begin(
        "D0T0", provider
    )
    assistant = ta.SerialCalls(replay, tool_budget=2)
    assistant.SHORT_REPORT_TOKENS = 512
    with pytest.raises(ValueError, match="input drift"):
        assistant.generate(MESSAGES, tools=TOOLS)
    assert len(requests) == 3


def test_no_max_tokens_keyword_on_normal_custom_providers():
    class Custom:
        def generate(self, messages, tools=None):
            return Response(content=REPORT)

    provider = Custom()
    tape = Tape.activity(StringIO()).begin("D0T0", provider)
    assistant = ta.SerialCalls(tape, tool_budget=1)
    assert assistant.generate(MESSAGES, tools=TOOLS).content == REPORT
    assert not assistant.length_limited and assistant.report_retries == 0


def test_no_third_repair_after_ordinary_retries_are_spent(wire):
    requests, responses = wire
    responses.extend([payload(""), payload(""), truncated()])
    wrapper = ta.SerialCalls(ta.DeepSeekModel(MODEL), tool_budget=3)
    with pytest.raises(RuntimeError, match="report retries were exhausted"):
        wrapper.generate(MESSAGES, tools=TOOLS)
    assert len(requests) == 3
    assert wrapper.report_retries == wrapper.REPORT_RETRIES


def test_short_answer_cannot_be_an_incomplete_or_legacy_call(wire):
    requests, responses = wire
    model = ta.DeepSeekModel("deepseek-chat")
    legacy = payload()
    legacy["choices"][0]["message"]["function_call"] = {
        "name": "lookup_directory",
        "arguments": "{}",
    }
    responses.extend([truncated(), payload(reason="tool_calls"), truncated(), legacy])
    for _ in range(2):
        wrapper = ta.SerialCalls(model, tool_budget=3)
        with pytest.raises(ValueError, match="native tool calls"):
            wrapper.generate(MESSAGES, tools=TOOLS)
        assert not wrapper.calls
    assert len(requests) == 4


def test_visible_transcript_omits_private_fields_even_on_repaired_report(wire):
    _, responses = wire
    report = payload()
    report["choices"][0]["message"]["reasoning_content"] = "PRIVATE-FINAL"
    responses.extend([truncated(), report])
    transcript = []
    answer = ta.run_agent(
        "Use the available evidence.",
        "Review the file.",
        ta.DeepSeekModel(MODEL),
        max_steps=2,
        finish_tool_batch=True,
        transcript=transcript,
    )
    assert answer == REPORT
    assert "PRIVATE-" not in json.dumps(transcript)
    assert not any("reasoning_content" in row for row in transcript)


def test_partial_proposal_does_not_create_a_company_receipt(wire):
    from scripts import check_relay

    requests, responses = wire
    responses.extend([truncated(), payload()])
    result = check_relay.run("directory", MODEL)
    check_relay.verify(result, "directory", MODEL)
    summary = result["summary"]
    assert not summary["evidence"] and not summary["passed"]
    assert summary["turns"] == 2 and summary["tokens"] == 46
    assert summary["ending"] == "output_length" and summary["length_limited"]
    assert summary["calls"] == summary["changes"] == 0
    assert len(requests) == 2 and "PRIVATE-" not in json.dumps(result)


def enterprise_call(uid, name, **args):
    item = call(uid, json.dumps(args))
    item["function"]["name"] = name
    return payload("", reason="tool_calls", calls=[item])


@pytest.mark.parametrize("model", [MODEL, "deepseek-chat"])
def test_fresh_decision_after_reads_executes_only_the_new_complete_request(wire, model):
    from scripts import check_relay

    requests, responses = wire
    _, _, _, uid, *_ = check_relay.prepare("memory")
    responses.extend(
        [
            enterprise_call("memory", "recall_agent_memory"),
            truncated(),
            enterprise_call(
                "new",
                "edit_file",
                resource=uid,
                text=check_relay.NOTE,
                append_to_revision="1",
            ),
            payload(f"Updated {uid}."),
        ]
    )
    doc = check_relay.run("memory", model)
    check_relay.verify(doc, "memory", model)
    result = doc["summary"]
    assert result["passed"] and result["changes"] == 1 and result["calls"] == 2
    assert result["decision_retries"] == 1 and result["length_limited"]
    assert result["report_retries"] == 0 and result["ending"] == "model"
    assert result["tokens"] == 4 * 23 and len(requests) == 4
    assert requests[2]["max_tokens"] == 4096
    assert requests[1]["tools"] == requests[2]["tools"]
    assert requests[1]["messages"][1:] == requests[2]["messages"][1:]
    assert "discarded in full" in requests[2]["messages"][0]["content"]
    assert requests[1]["messages"][0] == requests[3]["messages"][0]
    assert "PRIVATE-" not in json.dumps([requests, doc])
    assert [
        m["tool_call_id"] for m in requests[3]["messages"] if m["role"] == "tool"
    ] == ["memory", "new"]


@pytest.mark.parametrize("second", ["immediate", "later", "report_repair"])
def test_decision_recovery_never_reopens_twice_or_during_report_repair(wire, second):
    from scripts import check_relay

    requests, responses = wire
    responses.append(enterprise_call("directory", "lookup_directory"))
    if second == "report_repair":
        responses.append(payload(""))
    else:
        responses.append(truncated())
        if second == "later":
            responses.append(enterprise_call("inbox", "read_inbox"))
    responses.extend([truncated(), payload()])
    doc = check_relay.run("directory", MODEL)
    check_relay.verify(doc, "directory", MODEL)
    result = doc["summary"]
    assert result["decision_retries"] == int(second != "report_repair")
    assert result["ending"] == "output_length" and result["length_limited"]
    assert result["calls"] == 1 + (second == "later")
    assert "tools" not in requests[-1] and requests[-1]["max_tokens"] == 1024
    assert result["changes"] == 0 and not responses
    assert "PRIVATE-" not in json.dumps([requests, doc])


@pytest.mark.parametrize("guard", ["committed", "tokens", "tools"])
def test_length_after_a_change_or_budget_stop_cannot_reopen_tools(wire, guard):
    from morpheus.enterprise import tools as registry
    from scripts import check_relay

    requests, responses = wire
    ss, workspace, prompts, uid, *_ = check_relay.prepare("memory")
    first = (
        enterprise_call(
            "write", "edit_file", resource=uid, text="Saved.", append_to_revision="1"
        )
        if guard == "committed"
        else enterprise_call("read", "read_resource", resource=uid)
    )
    responses.extend([first, truncated(), payload()])
    tape = Tape.activity(StringIO(), token_budget=46 if guard == "tokens" else 100)
    registry.delegate(
        ss,
        workspace,
        prompts,
        MODEL,
        False,
        tape=tape,
        tool_budget=1 if guard == "tools" else 24,
    )
    assert len(requests) == 3 and tape.tokens == 69
    assert ss.execution["decision_retries"] == 0 and ss.execution["calls"] == 1
    assert ss.execution["ending"] == (
        "tool_budget" if guard == "tools" else "output_length"
    )
    assert "tools" not in requests[-1]
    assert ss.company.assets[uid].revision == 1 + (guard == "committed")


@pytest.mark.parametrize("model", [MODEL, "deepseek-chat"])
def test_truncated_json_with_impossible_usage_is_not_a_recovery_signal(wire, model):
    requests, responses = wire
    responses.append(payload(reason="length", generated=101, tokens=110))
    with pytest.raises(ValueError, match="completion token count"):
        ta.DeepSeekModel(model, max_tokens=100).generate(MESSAGES, tools=TOOLS)
    assert len(requests) == 1


def test_internal_malformed_sibling_rejects_whole_batch(wire):
    _, responses = wire
    responses.append(
        payload("", reason="tool_calls", calls=[call("ok"), call("bad", "{")])
    )
    with pytest.raises(ValueError, match="argument object"):
        ta.DeepSeekModel("deepseek-chat").generate(MESSAGES, tools=TOOLS)
