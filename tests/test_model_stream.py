"""ModelFlare recovery transport, entirely offline."""

import io
import json
from http.client import IncompleteRead, RemoteDisconnected
from ssl import SSLCertVerificationError
from urllib.error import HTTPError, URLError

import pytest

from morpheus.model import experiment, tinyagent as ta

MODEL = "glm-5.3-flash"
USAGE = {"prompt_tokens": 19, "completion_tokens": 11, "total_tokens": 30}
MESSAGES = [{"role": "user", "content": "Review the files."}]
TOOLS = [{"type": "function", "function": {"name": "read_resource"}}]


def reply(raw, content_type):
    obj = io.BytesIO(raw)
    obj.headers = {"Content-Type": content_type}
    return obj


def ordinary(model=MODEL, *, usage=USAGE):
    choice = {"finish_reason": "stop", "message": {"content": "Reported."}}
    payload = {"model": model, "choices": [choice], "usage": usage}
    return reply(json.dumps(payload).encode(), "application/json; charset=utf-8")


def frame(reason=None, **delta):
    choice = {"index": 0, "delta": delta, "finish_reason": reason}
    return {"id": "turn", "model": MODEL, "choices": [choice]}


def tool(index, uid=None, name="read_resource", args="{}"):
    item = {"index": index, "function": {"name": name, "arguments": args}}
    if uid is not None:
        item.update(id=uid, type="function")
    return item


def stream(*frames, usage=USAGE, done=True):
    lines = [b": keep-alive\r\n\r\nevent: message\r\n"]
    if usage is not None:
        frames += ({"choices": [], "usage": usage},)
    for obj in frames:
        data = obj if isinstance(obj, bytes) else json.dumps(obj, ensure_ascii=False).encode()
        lines.append(b"data: " + data + b"\r\n\r\n")
    if done:
        lines.append(b"data: [DONE]\n\n")
    return reply(b"".join(lines), "text/event-stream; charset=UTF-8")


@pytest.fixture
def wire(monkeypatch, tmp_path):
    monkeypatch.setattr(experiment, "ROOT", tmp_path)
    monkeypatch.setenv("MODELFLARE_BASE_URL", "https://modelflare.dev")
    monkeypatch.setenv("MODELFLARE_API_KEY", "external-fixture")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "internal-fixture")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "http://10.0.0.1:3000")
    requests, responses, sleeps = [], [], []

    def respond(req, timeout):
        assert responses, "unexpected network call"
        requests.append(req)
        obj = responses.pop(0)
        if isinstance(obj, Exception):
            raise obj
        return obj

    monkeypatch.setattr(ta, "urlopen", respond)
    monkeypatch.setattr(ta.time, "sleep", sleeps.append)
    return requests, responses, sleeps


@pytest.mark.parametrize("error", [RemoteDisconnected(), IncompleteRead(b""), TimeoutError()])
def test_negotiation_changes_only_transport_then_resets(wire, error):
    requests, responses, sleeps = wire
    responses.extend(
        [
            error,
            stream(
                frame(
                    role="assistant",
                    content="结果",
                    reasoning_content="private-fixture",
                ),
                frame("stop", content="已核对。"),
            ),
            ordinary(),
        ]
    )
    model = ta.DeepSeekModel(MODEL)
    report = model.generate(MESSAGES, tools=TOOLS)
    assert report.content == "结果已核对。" and not report.tool_call
    assert report.metadata == {
        "backend": MODEL,
        "total_tokens": 30,
        "reasoning_content": "private-fixture",
    }
    assert model.generate(MESSAGES, tools=TOOLS).content == "Reported."
    first, recovery, next_turn = requests
    assert first.data == next_turn.data
    assert first.get_header("Accept") is None
    assert recovery.get_header("Accept") == "text/event-stream"
    assert len({r.full_url for r in requests}) == 1
    assert all(r.get_header("Authorization") == "Bearer external-fixture" for r in requests)
    original = json.loads(first.data)
    assert "stream" not in original and "stream_options" not in original
    assert json.loads(recovery.data) == dict(
        original, stream=True, stream_options={"include_usage": True}
    )
    assert sleeps == [1]


def test_native_calls_reassemble_by_index_before_dispatch(wire):
    requests, responses, _ = wire
    responses.extend(
        [
            RemoteDisconnected(),
            stream(
                frame(role="assistant", reasoning_content="private-fixture"),
                frame(
                    tool_calls=[
                        tool(1, "B", "read_", '{"file":'),
                        tool(0, "A", "read_", "{"),
                    ]
                ),
                frame(
                    tool_calls=[
                        tool(0, name="resource", args='"file":"A"}'),
                        tool(1, name="resource", args='"B"}'),
                    ]
                ),
                frame("tool_calls"),
            ),
        ]
    )
    model = ta.DeepSeekModel(MODEL)
    result = model.generate(MESSAGES, tools=TOOLS)
    assert result.metadata["total_tokens"] == 30
    calls = [result.tool_call, *result.metadata["remaining"]]
    assert [c["id"] for c in calls] == ["A", "B"]
    assert all(c["function"]["name"] == "read_resource" for c in calls)
    assert [json.loads(c["function"]["arguments"]) for c in calls] == [
        {"file": "A"},
        {"file": "B"},
    ]
    assert len(requests) == 2


def test_length_event_discards_partial_batch_and_allows_only_a_new_short_report(wire):
    requests, responses, sleeps = wire
    responses.extend(
        [
            RemoteDisconnected(),
            stream(
                frame(
                    content="private-fixture",
                    tool_calls=[tool(0, "A"), tool(1, "B", args="{")],
                ),
                frame("length"),
            ),
            ordinary(),
        ]
    )
    model = ta.DeepSeekModel(MODEL)
    runner = ta.SerialCalls(model, tool_budget=8)
    result = runner.generate(MESSAGES, tools=TOOLS)
    assert result.content == "Reported." and runner.length_limited
    assert not result.tool_call and not runner.calls and not runner.pending
    assert "private-fixture" not in json.dumps(runner.history)
    assert len(requests) == 3 and sleeps == [1]
    last = json.loads(requests[-1].data)
    assert "stream" not in last and "tools" not in last and last["max_tokens"] == 1024


def test_lost_done_never_exposes_partial_tool_calls_and_retries_stay_bounded(wire):
    requests, responses, sleeps = wire
    responses.extend(
        [
            RemoteDisconnected(),
            stream(frame("tool_calls", tool_calls=[tool(0, "A")]), done=False),
            reply(b"data: private-fixture", "text/event-stream"),
        ]
    )
    with pytest.raises(RuntimeError, match="IncompleteRead") as error:
        ta.DeepSeekModel(MODEL).generate(MESSAGES, tools=TOOLS)
    assert "private-fixture" not in str(error.value)
    assert len(requests) == 3 and sleeps == [1, 2]
    assert requests[1].data == requests[2].data


@pytest.mark.parametrize(
    "invalid",
    [
        stream(frame(content="private-fixture")),
        stream(frame("stop"), usage=None),
        stream({"choices": [], "usage": USAGE}, frame("stop"), usage=None),
        stream(dict(frame("stop"), model="private-fixture")),
        stream(frame(), dict(frame("stop"), model="private-fixture")),
        stream({"choices": frame("stop")["choices"]}),
        stream(frame(), dict(frame("stop"), id="other")),
        stream(frame("stop"), frame(content="private-fixture")),
        stream(frame("tool_calls")),
        stream(frame("stop", role="user")),
        stream(frame("stop", function_call={"name": "private-fixture"})),
        stream({"error": {"message": "private-fixture"}}),
        stream({"model": MODEL, "choices": [{"index": False, "finish_reason": "stop"}]}),
        stream({"model": MODEL, "choices": frame()["choices"] * 2}),
        stream(frame("tool_calls", tool_calls=[tool(1, "A")])),
        stream(frame("tool_calls", tool_calls=[tool(False, "A")])),
        stream(frame("tool_calls", tool_calls=[tool(0, "A"), tool(1, "A")])),
        stream(frame("tool_calls", tool_calls=[tool(0, "A"), tool(1, "B", args="{")])),
        stream(frame("tool_calls", tool_calls=[tool(0, "A"), tool(1, None)])),
        stream(
            frame(tool_calls=[tool(0, "A")]),
            frame("tool_calls", tool_calls=[tool(0, "B")]),
        ),
        stream(frame("tool_calls", tool_calls=[dict(tool(0, "A"), type="other")])),
        stream(frame("stop", content=["private-fixture"])),
        stream(b"private-fixture"),
        reply(b"private-fixture", "text/plain"),
        ordinary(usage=None),
    ],
)
def test_malformed_or_unmetered_recoveries_fail_closed(wire, invalid):
    requests, responses, sleeps = wire
    responses.extend([RemoteDisconnected(), invalid])
    runner = ta.SerialCalls(ta.DeepSeekModel(MODEL), tool_budget=8)
    with pytest.raises(ValueError) as error:
        runner.generate(MESSAGES, tools=TOOLS)
    assert "private-fixture" not in str(error.value)
    assert len(requests) == 2 and sleeps == [1]
    assert not runner.calls and not runner.pending


@pytest.mark.parametrize(
    "changes",
    [
        {"prompt_tokens": True},
        {"completion_tokens": False},
        {"total_tokens": 30.0},
        {"prompt_tokens": 0, "total_tokens": 11},
        {"completion_tokens": -1, "total_tokens": 18},
        {"total_tokens": 31},
        {"completion_tokens": 101, "total_tokens": 120},
        {"prompt_tokens_details": {"cached_tokens": 20}},
        {"prompt_cache_hit_tokens": -1},
    ],
)
def test_length_does_not_bypass_metering(wire, changes):
    requests, responses, _ = wire
    responses.extend([RemoteDisconnected(), stream(frame("length"), usage=dict(USAGE, **changes))])
    with pytest.raises(ValueError, match="usage") as error:
        ta.DeepSeekModel(MODEL, max_tokens=100).generate(MESSAGES)
    assert not isinstance(error.value, ta.ModelLengthError)
    assert len(requests) == 2


@pytest.mark.parametrize(
    "error",
    [
        URLError("offline"),
        URLError(TimeoutError()),
        HTTPError("url", 503, "busy", {}, io.BytesIO()),
    ],
)
def test_http_and_connection_setup_failures_do_not_enable_streaming(wire, error):
    requests, responses, sleeps = wire
    responses.extend([error, ordinary()])
    assert ta.DeepSeekModel(MODEL).generate(MESSAGES).content == "Reported."
    assert requests[0].data == requests[1].data and sleeps == [1]


@pytest.mark.parametrize("official", [False, True])
def test_no_stream_on_official_or_internal_routes(wire, monkeypatch, official):
    requests, responses, _ = wire
    if official:
        monkeypatch.setenv("DEEPSEEK_BASE_URL", "")
    responses.extend([RemoteDisconnected(), ordinary(experiment.PRIMARY)])
    assert ta.DeepSeekModel(experiment.PRIMARY).generate(MESSAGES).content == "Reported."
    assert requests[0].data == requests[1].data
    assert all("stream" not in json.loads(r.data) for r in requests)


def test_json_relay_response_is_still_checked_and_counts_against_same_attempts(wire):
    requests, responses, sleeps = wire
    responses.extend([URLError("offline"), RemoteDisconnected(), ordinary()])
    result = ta.DeepSeekModel(MODEL).generate(MESSAGES)
    assert result.content == "Reported." and result.metadata["total_tokens"] == 30
    assert requests[0].data == requests[1].data and requests[1].data != requests[2].data
    assert sleeps == [1, 2]


def test_terminal_metering_and_json_buffers_survive_a_metering_wrapper(wire):
    requests, responses, _ = wire
    responses.extend(
        [
            RemoteDisconnected(),
            stream(frame("stop", content="Complete."), {"usage": USAGE}, usage=None),
            RemoteDisconnected(),
            io.BytesIO(ordinary().getvalue()),
        ]
    )
    model = ta.DeepSeekModel(MODEL)
    assert model.generate(MESSAGES).content == "Complete."
    assert model.generate(MESSAGES).content == "Reported."
    assert len(requests) == 4


def test_conflicting_terminal_usage_never_generates_a_second_decision(wire):
    requests, responses, _ = wire
    responses.extend(
        [
            RemoteDisconnected(),
            stream(
                dict(frame("stop", content="private-fixture"), usage=USAGE),
                usage=dict(USAGE, completion_tokens=14, total_tokens=33),
            ),
        ]
    )
    with pytest.raises(ValueError, match="Conflicting relay usage"):
        ta.DeepSeekModel(MODEL).generate(MESSAGES)
    assert len(requests) == 2


@pytest.mark.parametrize("padding", [{}, {"content": ""}, {"content": " "}])
def test_relay_can_prefix_the_upstream_decision_with_a_keepalive(wire, padding):
    requests, responses, _ = wire
    preface = dict(frame(role="assistant", **padding), id="relay")
    responses.extend(
        [
            RemoteDisconnected(),
            stream(
                preface,
                frame(role="assistant"),
                frame("tool_calls", tool_calls=[tool(0, "real")]),
            ),
        ]
    )
    result = ta.DeepSeekModel(MODEL).generate(MESSAGES, tools=TOOLS)
    assert result.tool_call["id"] == "real" and result.content == ""
    assert len(requests) == 2


@pytest.mark.parametrize(
    "previous",
    [
        frame(role="assistant", content=" A"),
        frame(role="assistant", content=" ", reasoning_content="hidden"),
        frame(role="assistant", content=" ", tool_calls=[tool(0, "first")]),
        frame(role="user", content=" "),
        frame("stop", role="assistant", content=" "),
        dict(frame(role="assistant", content=" "), usage=USAGE),
        dict(frame(role="assistant", content=" "), model="another"),
    ],
)
def test_real_content_or_mismatched_model_cannot_be_a_keepalive(wire, previous):
    requests, responses, _ = wire
    responses.extend(
        [
            RemoteDisconnected(),
            stream(dict(previous, id="relay"), frame("stop", content="other")),
        ]
    )
    with pytest.raises(ValueError):
        ta.DeepSeekModel(MODEL).generate(MESSAGES)
    assert len(requests) == 2


def test_only_first_space_can_be_skipped_and_does_not_supply_upstream_identity(wire):
    _, responses, _ = wire
    preface = dict(frame(role="assistant", content=" "), id="relay")
    for remainder in (
        [preface, frame("stop", content="answer")],
        [{"id": "turn", "choices": frame("stop", content="answer")["choices"]}],
        [frame(content="begin"), dict(frame("stop", content="end"), id="another")],
    ):
        responses.extend([RemoteDisconnected(), stream(preface, *remainder)])
        with pytest.raises(ValueError):
            ta.DeepSeekModel(MODEL).generate(MESSAGES)


@pytest.mark.parametrize("wrapped", [True, False])
def test_relay_certificate_error_never_produces_a_decision(wire, wrapped):
    requests, responses, _ = wire
    error = SSLCertVerificationError("private-fixture")
    responses.extend([URLError(error) if wrapped else error] * 3)
    with pytest.raises(ta.RelayCertificateError) as exc:
        ta.DeepSeekModel(MODEL).generate(MESSAGES, tools=TOOLS)
    assert "private-fixture" not in str(exc.value)
    assert len(requests) == 3


@pytest.mark.parametrize(
    "error,category",
    [
        ({"code": 401, "message": "private-fixture"}, "access_or_credit"),
        ({"code": 400, "message": "invalid private-fixture"}, "invalid_request"),
        ({"message": "policy private-fixture"}, "policy"),
        ({"message": "private-fixture"}, "unclassified"),
    ],
)
def test_fatal_stream_event_is_scrubbed_and_not_retried(wire, error, category):
    from morpheus.model.stream import RelayEventError

    requests, responses, _ = wire
    responses.extend([RemoteDisconnected(), stream({"error": error})])
    with pytest.raises(RelayEventError) as exc:
        ta.DeepSeekModel(MODEL).generate(MESSAGES, tools=TOOLS)
    assert "private-fixture" not in str(exc.value)
    assert exc.value.diagnostic["category"] == category and not exc.value.diagnostic["after_finish"]
    assert len(requests) == 2


def test_transient_stream_error_drops_partial_tool_batch_before_recovery(wire):
    requests, responses, _ = wire
    responses.extend(
        [
            RemoteDisconnected(),
            stream(
                frame(tool_calls=[tool(0, "A")]),
                {"error": {"code": 503, "message": "private-fixture"}},
            ),
            ordinary(),
        ]
    )
    runner = ta.SerialCalls(ta.DeepSeekModel(MODEL), tool_budget=8)
    result = runner.generate(MESSAGES, tools=TOOLS)
    assert len(requests) == 3 and result.content == "Reported."
    assert not result.tool_call and not runner.pending and not runner.calls
    assert "private-fixture" not in json.dumps(runner.history)
