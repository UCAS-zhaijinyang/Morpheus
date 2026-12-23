"""ModelFlare recovery transport, entirely offline."""

import io
import json
from http.client import IncompleteRead, RemoteDisconnected
from ssl import SSLCertVerificationError
from urllib.error import HTTPError, URLError

import pytest

from morpheus.enterprise.checkpoint import Tape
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
        data = (
            obj
            if isinstance(obj, bytes)
            else json.dumps(obj, ensure_ascii=False).encode()
        )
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


@pytest.mark.parametrize(
    "error", [RemoteDisconnected(), IncompleteRead(b""), TimeoutError()]
)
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
    assert all(
        r.get_header("Authorization") == "Bearer external-fixture" for r in requests
    )
    original = json.loads(first.data)
    assert "stream" not in original and "stream_options" not in original
    assert json.loads(recovery.data) == dict(
        original, stream=True, stream_options={"include_usage": True}
    )
    assert sleeps == [1]


def test_native_calls_reassemble_by_index_before_dispatch_then_replay(wire):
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
    log = io.StringIO()
    for prior in (False, True):
        saved = json.loads(log.getvalue()) if prior else None
        tape = Tape.activity(log, saved, token_budget=50).begin("D0T0", model)
        result = tape.generate(MESSAGES, tools=TOOLS)
        tape.finish()
        assert tape.tokens == 30
        calls = [result.tool_call, *result.metadata["remaining"]]
        assert [c["id"] for c in calls] == ["A", "B"]
        assert all(c["function"]["name"] == "read_resource" for c in calls)
        assert [json.loads(c["function"]["arguments"]) for c in calls] == [
            {"file": "A"},
            {"file": "B"},
        ]
        assert "private-fixture" not in log.getvalue()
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
    log = io.StringIO()
    model = ta.DeepSeekModel(MODEL)
    tape = Tape.activity(log, token_budget=100).begin("D0T0", model)
    runner = ta.SerialCalls(tape, tool_budget=8)
    result = runner.generate(MESSAGES, tools=TOOLS)
    tape.finish()
    assert result.content == "Reported." and runner.length_limited
    assert not result.tool_call and not runner.calls and not runner.pending
    assert tape.tokens == 60 and tape.calls[0]["finish_reason"] == "length"
    assert "private-fixture" not in log.getvalue() + json.dumps(runner.history)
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
        stream(
            {"model": MODEL, "choices": [{"index": False, "finish_reason": "stop"}]}
        ),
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
    responses.extend(
        [RemoteDisconnected(), stream(frame("length"), usage=dict(USAGE, **changes))]
    )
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
    assert (
        ta.DeepSeekModel(experiment.PRIMARY).generate(MESSAGES).content == "Reported."
    )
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


@pytest.fixture
def calendar_wire(wire, tmp_path, monkeypatch):
    from scripts import generate_calendar_batch as batch

    batch.init(tmp_path, ("internet",))
    batch.publish(tmp_path / "budget.json", {"usd": None})
    monkeypatch.setattr(
        ta, "urlopen", batch.metered(tmp_path, "internet", ta.urlopen, MODEL)
    )
    return batch, *wire


@pytest.mark.parametrize("wrapped", [True, False])
def test_calendar_tls_verification_failure_never_produces_a_decision(
    calendar_wire, tmp_path, wrapped
):
    batch, requests, responses, sleeps = calendar_wire
    for _ in range(3):
        error = SSLCertVerificationError("private-fixture")
        responses.append(URLError(error) if wrapped else error)
    with pytest.raises(ta.RelayCertificateError) as exc:
        ta.DeepSeekModel(MODEL).generate(MESSAGES, TOOLS)
    assert isinstance(exc.value, ta.RelayUnavailable)
    assert "private-fixture" not in str(exc.value)
    assert len(requests) == 3 and sleeps == [1, 2]
    assert len({r.data for r in requests}) == 1
    with batch.contextlib.closing(batch.connect(tmp_path)) as db:
        assert db.execute("select http,error from calls").fetchall() == [
            (None, "SSLCertVerificationError")
        ] * 3
        assert db.execute(
            "select inflight,responses,errors from totals"
        ).fetchone() == (0, 0, 3)


def test_calendar_switches_to_stream_after_first_disconnect_and_retries_broken_stream(
    calendar_wire, tmp_path
):
    batch, requests, responses, _ = calendar_wire
    # A partial tool proposal should never be returned to the harness.
    lost = stream(
        frame("tool_calls", tool_calls=[tool(0, "not-delivered")]), done=False
    )
    ok = stream(frame("stop", content="Recovered."))
    lost.status = ok.status = 200
    responses.extend([RemoteDisconnected(), lost, ok])
    reply = ta.DeepSeekModel(MODEL).generate(MESSAGES, TOOLS)
    assert reply.content == "Recovered." and reply.tool_call is None
    assert [json.loads(r.data).get("stream", False) for r in requests] == [
        False,
        True,
        True,
    ]
    assert requests[1].data == requests[2].data
    with batch.contextlib.closing(batch.connect(tmp_path)) as db:
        attempts = db.execute(
            "select request_hash,error from calls order by id"
        ).fetchall()
    assert len({key for key, _ in attempts}) == 1
    assert [error for _, error in attempts] == [
        "RemoteDisconnected",
        "IncompleteRead",
        None,
    ]


def test_calendar_exhausts_broken_streams_without_returning_a_tool(
    calendar_wire, tmp_path
):
    batch, requests, responses, _ = calendar_wire
    responses.append(URLError(RemoteDisconnected()))
    for _ in range(4):
        lost = stream(frame("tool_calls", tool_calls=[tool(0, "lost")]), done=False)
        lost.status = 200
        responses.append(lost)
    with pytest.raises(ta.RelayUnavailable, match="IncompleteRead"):
        ta.DeepSeekModel(MODEL).generate(MESSAGES, TOOLS)
    assert len(requests) == 5
    assert all(json.loads(r.data)["stream"] for r in requests[1:])
    assert len({r.data for r in requests[1:]}) == 1
    with batch.contextlib.closing(batch.connect(tmp_path)) as db:
        assert db.execute(
            "select inflight,attempts,responses,errors from totals"
        ).fetchone() == (0, 5, 0, 5)


def test_calendar_400_is_classified_without_retry_or_exposing_body(
    calendar_wire, tmp_path, capsys
):
    batch, requests, responses, _ = calendar_wire
    body = io.BytesIO(b'{"error":{"message":"missing tool_call_id private-fixture"}}')
    responses.append(HTTPError("url", 400, "bad request", {}, body))
    with pytest.raises(RuntimeError, match="HTTP 400") as exc:
        ta.DeepSeekModel(MODEL).generate(MESSAGES, TOOLS)
    assert not isinstance(exc.value, ta.RelayUnavailable)
    assert len(requests) == 1 and capsys.readouterr().out.strip() == "HTTP400_tools"
    with batch.contextlib.closing(batch.connect(tmp_path)) as db:
        assert db.execute("select http,error from calls").fetchall() == [
            (400, "HTTP400_tools")
        ]


@pytest.mark.parametrize(
    "model,detail,expected,repeat",
    [
        ("gpt-6-luna", {}, "generic", True),
        ("gpt-6-luna", {"param": "max_tokens"}, "parameter", False),
        ("gpt-6-luna", {"message": "unsupported field"}, "parameter", False),
        ("gpt-6-luna", {"message": "private-fixture"}, "parameter", False),
        ("gpt-6-luna", {"code": "content_policy"}, "policy", False),
        ("gpt-6-luna", {"code": "context_length_exceeded"}, "context", False),
        ("gpt-6-luna", {"message": "missing tool_call_id"}, "tools", False),
        ("gpt-6-luna", {"code": "insufficient_quota"}, "access", False),
        ("gemini-3.5-flash-lite", {}, "generic", False),
    ],
)
def test_only_luna_can_retry_a_generic_400(
    wire, tmp_path, monkeypatch, capsys, model, detail, expected, repeat
):
    from scripts import generate_calendar_batch as batch

    requests, responses, sleeps = wire
    batch.init(tmp_path, ("internet",))
    batch.publish(tmp_path / "budget.json", {"usd": None})
    monkeypatch.setattr(
        ta, "urlopen", batch.metered(tmp_path, "internet", ta.urlopen, model)
    )
    error = dict(type="invalid_request_error", message="Invalid request.")
    error.update(detail)
    body = io.BytesIO(json.dumps({"error": error}).encode())
    responses.append(HTTPError("url", 400, "bad request", {}, body))
    if repeat:
        ok = ordinary(model)
        ok.status = 200
        responses.append(ok)
        answer = ta.DeepSeekModel(model).generate(MESSAGES, TOOLS)
        assert answer.content == "Reported." and answer.tool_call is None
        assert sleeps == [2] and requests[0].data == requests[1].data
    else:
        with pytest.raises(RuntimeError, match="HTTP 400"):
            ta.DeepSeekModel(model).generate(MESSAGES, TOOLS)
        assert not sleeps
    assert len(requests) == 1 + int(repeat)
    assert capsys.readouterr().out.strip() == "HTTP400_" + expected
    with batch.contextlib.closing(batch.connect(tmp_path)) as db:
        assert db.execute(
            "select inflight,attempts,responses,errors from totals"
        ).fetchone() == (0, len(requests), int(repeat), 1)


@pytest.mark.parametrize(
    "model,detail,rebuild",
    [
        ("gpt-6-luna", {"message": "request rejected"}, True),
        ("gpt-6-luna", {"param": "messages[2].content"}, True),
        ("gpt-6-luna", {"param": "messages"}, True),
        ("gpt-6-luna", {"param": "max_tokens"}, False),
        ("gpt-6-luna", {"param": "temperature"}, False),
        ("gpt-6-luna", {"message": "unsupported request"}, False),
        ("gpt-6-luna", {"message": "content policy", "param": "messages"}, False),
        ("gpt-6-luna", {"message": "context length exceeded"}, False),
        ("gpt-6-luna", {"message": "missing tool_call_id"}, False),
        ("gpt-6-luna", {"message": "insufficient_quota"}, False),
        ("gemini-3.5-flash-lite", {"param": "messages[2].content"}, False),
    ],
)
def test_luna_400_followup_is_metered_once_and_never_resent_in_place(
    wire, tmp_path, monkeypatch, capsys, model, detail, rebuild
):
    from scripts import generate_calendar_batch as batch

    requests, responses, sleeps = wire
    batch.init(tmp_path, ("internet",))
    batch.publish(tmp_path / "budget.json", {"usd": None})
    monkeypatch.setattr(
        ta, "urlopen", batch.metered(tmp_path, "internet", ta.urlopen, model)
    )
    history = MESSAGES + [
        {"role": "assistant", "tool_calls": [tool(0, "ref")]},
        {"role": "tool", "tool_call_id": "ref", "content": "Observed."},
    ]
    error = dict(type="invalid_request_error", message="private-fixture")
    error.update(detail)
    body = io.BytesIO(json.dumps({"error": error}).encode())
    responses.append(HTTPError("url", 400, "rejected", {}, body))
    with pytest.raises(RuntimeError, match="HTTP 400") as exc:
        ta.DeepSeekModel(model).generate(history, TOOLS)
    assert isinstance(exc.value, batch.RejectedFollowup) is rebuild
    assert not isinstance(exc.value, ta.RelayUnavailable)
    assert len(requests) == 1 and not sleeps and body.closed
    assert "private-fixture" not in capsys.readouterr().out
    with batch.contextlib.closing(batch.connect(tmp_path)) as db:
        assert db.execute(
            "select inflight,attempts,responses,errors from totals"
        ).fetchone() == (0, 1, 0, 1)
        category = db.execute("select error from calls").fetchone()[0]
        assert (category == "HTTP400_followup") is rebuild


@pytest.mark.parametrize(
    "detail,category",
    [
        ({"code": "insufficient_quota", "message": "rate limit"}, "credit"),
        ({"message": "账户余额不足"}, "credit"),
        ({"message": "content policy"}, "policy"),
        ({"type": "permission_denied"}, "access"),
        ({"code": "rate_limit_exceeded"}, "rate"),
        ({"message": "service unavailable"}, "service"),
        ({"message": "unrecognized"}, "unclassified"),
        (None, "unclassified"),
    ],
)
def test_gateway_denial_is_metered_and_redacted(wire, tmp_path, monkeypatch, detail, category):
    from scripts import generate_calendar_batch as batch

    requests, responses, sleeps = wire
    batch.init(tmp_path, ("internet",))
    batch.publish(tmp_path / "budget.json", {"usd": None})
    monkeypatch.setattr(ta, "urlopen", batch.metered(tmp_path, "internet", ta.urlopen, MODEL))
    raw = json.dumps({"error": detail, "prompt": "private-fixture"}) if detail else "<html>"
    responses.append(HTTPError("url", 403, "forbidden", {}, io.BytesIO(raw.encode())))
    with pytest.raises(RuntimeError, match="403"):
        ta.DeepSeekModel(MODEL).generate(MESSAGES, TOOLS)
    assert len(requests) == 1 and not sleeps
    pause = batch.read(tmp_path / "PAUSED")
    assert pause["request_id"] == 1 and pause["reason"] == "gateway_403"
    assert pause["category"] == category and "private-fixture" not in json.dumps(pause)
    with batch.contextlib.closing(batch.connect(tmp_path)) as db:
        assert db.execute("select http,error from calls").fetchall() == [(403, "HTTP403_" + category)]
        assert db.execute("select errors,inflight from totals").fetchone() == (1, 0)


@pytest.mark.parametrize("flag", [None, "STOP", "PAUSED"])
def test_luna_generic_400_retry_is_bounded_and_respects_pause(
    wire, tmp_path, monkeypatch, flag
):
    from scripts import generate_calendar_batch as batch

    model = "gpt-6-luna"
    requests, responses, _ = wire
    batch.init(tmp_path, ("internet",))
    batch.publish(tmp_path / "budget.json", {"usd": None})
    monkeypatch.setattr(
        ta, "urlopen", batch.metered(tmp_path, "internet", ta.urlopen, model)
    )
    for _ in range(2):
        body = io.BytesIO(b'{"error":{"type":"invalid_request_error"}}')
        responses.append(HTTPError("url", 400, "bad request", {}, body))
    if flag:
        monkeypatch.setattr(ta.time, "sleep", lambda _: (tmp_path / flag).touch())
    with pytest.raises(batch.Pause if flag else RuntimeError) as error:
        ta.DeepSeekModel(model).generate(MESSAGES, TOOLS)
    assert not isinstance(error.value, ta.RelayUnavailable)
    assert len(requests) == (1 if flag else 2)
    assert len({request.data for request in requests}) == 1


@pytest.mark.parametrize("flag", ["STOP", "PAUSED"])
def test_calendar_stops_during_stream_retry_backoff(
    calendar_wire, tmp_path, monkeypatch, flag
):
    batch, requests, responses, _ = calendar_wire
    responses.extend([RemoteDisconnected(), IncompleteRead(b"")])

    def stop_during_backoff(delay):
        if len(requests) == 2:
            (tmp_path / flag).touch()

    monkeypatch.setattr(ta.time, "sleep", stop_during_backoff)
    with pytest.raises(batch.Pause, match=flag):
        ta.DeepSeekModel(MODEL).generate(MESSAGES, TOOLS)
    assert len(requests) == 2
    assert (tmp_path / flag).exists()


@pytest.mark.parametrize(
    "error",
    [
        {"code": "503", "message": "temporarily unavailable"},
        {"code": "upstream_error", "message": "upstream read timeout"},
        {"message": "read: unexpected EOF"},
        {"code": 524, "message": "upstream timed out"},
    ],
)
def test_calendar_retries_explicit_upstream_failure_without_dispatching_partial_calls(
    calendar_wire, tmp_path, error
):
    batch, requests, responses, _ = calendar_wire
    lost = stream(
        frame(tool_calls=[tool(0, "discard")]),
        {"error": error},
        usage=None,
    )
    ok = stream(frame("stop", content="Recovered."))
    lost.status = ok.status = 200
    responses.extend([RemoteDisconnected(), lost, ok])
    answer = ta.DeepSeekModel(MODEL).generate(MESSAGES, TOOLS)
    assert not answer.tool_call and answer.content == "Recovered."
    assert len(requests) == 3 and requests[1].data == requests[2].data
    assert not (tmp_path / "PAUSED").exists()
    with batch.contextlib.closing(batch.connect(tmp_path)) as db:
        assert db.execute("select error from calls where id=2").fetchone() == (
            "RelayStreamInterrupted",
        )
        assert db.execute(
            "select responses,errors,inflight from totals"
        ).fetchone() == (1, 2, 0)


@pytest.mark.parametrize(
    "code,message,category",
    [
        (403, "timeout private-fixture", "access_or_credit"),
        (429, "insufficient balance private-fixture", "access_or_credit"),
        (503, "content filter timeout private-fixture", "policy"),
        (None, "private-fixture", "unclassified"),
        (400, "invalid request timeout private-fixture", "invalid_request"),
    ],
)
def test_calendar_never_retries_unclassified_or_permanent_stream_failures(
    calendar_wire, tmp_path, capsys, code, message, category
):
    batch, requests, responses, _ = calendar_wire
    bad = stream(
        frame(content="private-fixture"),
        {"error": {"code": code, "message": message}},
        usage=None,
    )
    bad.status = 200
    responses.extend([RemoteDisconnected(), bad])
    with pytest.raises(ValueError):
        ta.DeepSeekModel(MODEL).generate(MESSAGES, TOOLS)
    record = batch.read(tmp_path / "PAUSED")
    assert len(requests) == 2 and record["reason"] == "relay_error_event"
    assert record["detail"] == dict(category=category, status=code, after_finish=False)
    assert "private-fixture" not in json.dumps(record) + capsys.readouterr().out


@pytest.mark.parametrize(
    "bad,reason",
    [
        (stream(frame("stop"), usage=None), "relay_missing_usage"),
        (stream(frame("stop"), usage=dict(USAGE, total_tokens=32)), "relay_usage"),
        (
            stream(
                frame("length"),
                usage=dict(USAGE, completion_tokens=101, total_tokens=999),
            ),
            "relay_usage",
        ),
        (
            stream(
                frame("length"),
                usage=dict(
                    USAGE,
                    completion_tokens=101,
                    total_tokens=120,
                    prompt_cache_hit_tokens=20,
                ),
            ),
            "relay_cache_usage",
        ),
        (
            ordinary(
                "wrong", usage=dict(USAGE, completion_tokens=101, total_tokens=120)
            ),
            "relay_model",
        ),
        (stream(dict(frame("stop"), model="private-fixture")), "relay_model"),
        (stream(frame(), dict(frame("stop"), id="private-fixture")), "relay_identity"),
        (
            stream({"error": {"code": 401, "message": "private-fixture"}}),
            "relay_error_event",
        ),
        (
            stream({"error": {"code": 503, "message": "quota private-fixture"}}),
            "relay_error_event",
        ),
        (stream(frame("stop"), {"error": {"code": 503}}), "relay_error_event"),
        (stream({"model": "wrong", "error": {"code": 503}}), "relay_model"),
        (stream({"error": {"code": 503}, "usage": USAGE}), "relay_error_event"),
        (stream(b"private-fixture"), "relay_encoding"),
    ],
)
def test_rejected_streams_keep_protection_and_record_only_safe_reason(
    calendar_wire, tmp_path, capsys, bad, reason
):
    batch, requests, responses, _ = calendar_wire
    bad.status = 200
    responses.extend([RemoteDisconnected(), bad])
    with pytest.raises(ValueError):
        ta.DeepSeekModel(MODEL, max_tokens=100).generate(MESSAGES, TOOLS)
    assert len(requests) == 2
    paused = batch.read(tmp_path / "PAUSED")
    assert (
        paused["request_id"] == 2
        and paused["stream"] is True
        and paused["reason"] == reason
    )
    assert "private-fixture" not in json.dumps(paused) + capsys.readouterr().out
    with batch.contextlib.closing(batch.connect(tmp_path)) as db:
        assert db.execute("select error from calls where id=2").fetchone() == (reason,)
        assert db.execute(
            "select responses,errors,inflight from totals"
        ).fetchone() == (0, 2, 0)


@pytest.mark.parametrize("finish", ["length", "tool_calls", "stop"])
def test_oversized_decision_is_metered_but_never_dispatched_or_checkpointed(
    calendar_wire, tmp_path, capsys, finish
):
    batch, requests, responses, _ = calendar_wire
    bad = stream(
        frame(finish, content="private-fixture", tool_calls=[tool(0, "discard")]),
        usage=dict(
            USAGE,
            completion_tokens=101,
            total_tokens=120,
            prompt_tokens_details={"cached_tokens": 4},
        ),
    )
    bad.status = 200
    responses.extend([RemoteDisconnected(), bad])
    log = io.StringIO()
    tape = Tape.activity(log).begin("D0T0", ta.DeepSeekModel(MODEL, max_tokens=100))
    runner = ta.SerialCalls(tape, tool_budget=8)
    with pytest.raises(batch.RejectedDraft):
        runner.generate(MESSAGES, tools=TOOLS)
    assert (
        not runner.pending
        and not runner.calls
        and not tape.calls
        and not log.getvalue()
    )
    assert len(requests) == 2 and not (tmp_path / "PAUSED").exists()
    assert "private-fixture" not in capsys.readouterr().out
    with batch.contextlib.closing(batch.connect(tmp_path)) as db:
        assert db.execute(
            "select backend,input,output,cached,error from calls where id=2"
        ).fetchone() == (MODEL, 19, 101, 4, "relay_output_limit")
        assert db.execute(
            "select responses,errors,inflight from totals"
        ).fetchone() == (0, 2, 0)
        a, b, c = batch.EXTERNAL_RATES[MODEL]
        assert db.execute("select estimate from totals").fetchone()[0] == pytest.approx(
            (15 * a + 4 * b + 101 * c) / 1e6
        )


@pytest.mark.parametrize("guard", ["read", "changed", "budget", "second_overrun"])
def test_calendar_glm_retries_one_metered_turn_and_replays_the_receipts(
    calendar_wire, tmp_path, guard
):
    batch, requests, responses, _ = calendar_wire
    first = stream(
        frame(
            "tool_calls", reasoning_content="hidden-first", tool_calls=[tool(0, "ok")]
        )
    )

    def oversized():
        return stream(
            frame(
                "tool_calls", content="private-fixture", tool_calls=[tool(0, "discard")]
            ),
            usage=dict(USAGE, completion_tokens=16000, total_tokens=16019),
        )

    follow = [oversized()] if guard == "second_overrun" else []
    responses.extend([first, oversized(), *follow, ordinary()])
    for item in responses:
        item.status = 200
    model = ta.DeepSeekModel(MODEL, max_tokens=12288)
    initial = [{"role": "system", "content": "Review."}, *MESSAGES]
    saved = None
    for _ in range(2):
        buf = io.StringIO()
        tape = Tape.activity(
            buf, saved, token_budget=16049 if guard == "budget" else 100000
        ).begin("D0T0", model)
        runner = ta.SerialCalls(
            tape,
            tool_budget=8,
            can_retry_decision=lambda: guard != "changed"
            and tape.tokens < tape.token_budget,
        )
        call = runner.generate(initial, tools=TOOLS).tool_call
        assert call["id"] == "ok"
        observed = [
            *initial,
            {"role": "assistant", "tool_calls": [call]},
            {"role": "tool", "tool_call_id": "ok", "content": "Receipt."},
        ]
        answer = runner.generate(observed, tools=TOOLS)
        assert not answer.tool_call and answer.content == "Reported."
        assert runner.length_limited and runner.calls == 1 and not runner.pending
        assert runner.decision_retries == int(guard in ("read", "second_overrun"))
        assert runner.report_retries == int(guard != "read")
        tape.finish()
        assert tape.tokens == 60 + 16019 * (1 + len(follow))
        row = json.loads(buf.getvalue())
        assert len(row["calls"]) == 2
        assert (
            "hidden-first" not in buf.getvalue()
            and "private-fixture" not in buf.getvalue()
        )
        if saved:
            assert saved == row
        saved = row
    assert len(requests) == 3 + len(follow)
    retry = json.loads(requests[2].data)
    assert "private-fixture" not in json.dumps(
        retry
    ) and "hidden-first" not in json.dumps(retry)
    assert "Receipt." in json.dumps(retry)
    if guard in ("read", "second_overrun"):
        assert retry["tools"] == TOOLS and retry["max_tokens"] == 4096
    if guard != "read":
        final = json.loads(requests[-1].data)
        assert "tools" not in final and final["max_tokens"] == 1024
    with batch.contextlib.closing(batch.connect(tmp_path)) as db:
        keys = db.execute(
            "select request_hash, error from calls order by id"
        ).fetchall()
        assert [v["key"] for v in saved["calls"]] == [k for k, e in keys if e is None]
        markers = saved["calls"][-1]["relay_overruns"]
        assert [v["key"] for v in markers] == [
            k for k, e in keys if e == "relay_output_limit"
        ]
        assert db.execute(
            "select responses,errors,inflight from totals"
        ).fetchone() == (2, 1 + len(follow), 0)
    assert not (tmp_path / "PAUSED").exists()


def test_calendar_glm_overrun_cannot_accept_oversized_short_report(calendar_wire):
    batch, requests, responses, _ = calendar_wire
    responses.extend(
        [
            stream(frame("tool_calls", tool_calls=[tool(0, "ok")])),
            ordinary(usage=dict(USAGE, completion_tokens=13000, total_tokens=13019)),
            ordinary(usage=dict(USAGE, completion_tokens=1025, total_tokens=1044)),
        ]
    )
    for response in responses:
        response.status = 200
    log = io.StringIO()
    tape = Tape.activity(log).begin("D0T0", ta.DeepSeekModel(MODEL, max_tokens=12288))
    runner = ta.SerialCalls(tape, tool_budget=1)
    first = runner.generate(MESSAGES, tools=TOOLS)
    observed = [
        *MESSAGES,
        {"role": "assistant", "tool_calls": [first.tool_call]},
        {"role": "tool", "tool_call_id": "ok", "content": "Receipt."},
    ]
    with pytest.raises(batch.RejectedDraft):
        runner.generate(observed, tools=TOOLS)
    assert len(requests) == 3 and not log.getvalue()
    assert "tools" not in json.loads(requests[-1].data)
