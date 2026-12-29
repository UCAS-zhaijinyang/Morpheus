"""Transport accounting with offline wire responses and out-of-order worker completion."""

from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from threading import Event
from urllib.error import HTTPError

import pytest

from morpheus.model import experiment, tinyagent
from morpheus.simulation.assistant import CompanyModel
from morpheus.simulation.metrics import model_request_id, summary, transport_usage


MODEL = "gpt-6-luna"


def answer(completion=7):
    response = BytesIO(
        json.dumps(
            {
                "model": MODEL,
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": "ok", "reasoning_content": "private-trace"},
                    }
                ],
                "usage": {
                    "prompt_tokens": 20,
                    "completion_tokens": completion,
                    "total_tokens": 20 + completion,
                },
            }
        ).encode()
    )
    response.headers = {"Content-Type": "application/json"}
    return response


def error(code):
    return HTTPError("private-endpoint", code, "private-detail", {}, None)


@pytest.fixture
def wire(monkeypatch, tmp_path):
    monkeypatch.setattr(experiment, "ROOT", tmp_path)
    monkeypatch.setenv("MODELFLARE_BASE_URL", "https://modelflare.dev")
    monkeypatch.setenv("MODELFLARE_API_KEY", "private-credential")
    monkeypatch.setattr(tinyagent, "urlopen", lambda *_, **kw: pytest.fail("network access"))
    waits = []
    monkeypatch.setattr(tinyagent.time, "sleep", waits.append)
    return waits


def test_inflight_snapshot_and_worker_ids_are_independent_of_completion_order(wire, monkeypatch):
    ready, resume = Event(), Event()
    model = CompanyModel(MODEL, max_calls=2)

    def respond(request, timeout):
        if model_request_id.get() == 2:
            ready.set()
            assert resume.wait(5)
            return answer()
        assert model_request_id.get() == 1
        raise error(401)

    def run(number):
        token = model_request_id.set(number)
        try:
            return model.choose("private-prompt")
        finally:
            model_request_id.reset(token)
            assert transport_usage.get() is None

    monkeypatch.setattr(tinyagent, "urlopen", respond)
    with ThreadPoolExecutor(max_workers=2) as pool:
        second = pool.submit(run, 2)
        try:
            assert ready.wait(5)
            with pytest.raises(RuntimeError, match="401"):
                pool.submit(run, 1).result(timeout=5)
            before = model.usage()
            assert before["completed"] == 0 and before["failed"] == 1
            assert [row["status"] for row in before["requests"]] == ["failed", "incomplete"]
            with pytest.raises(ValueError, match="request limit"):
                model.generate([])
        finally:
            resume.set()
        assert second.result(timeout=5) == "ok"
    assert before["requests"][1]["status"] == "incomplete"
    result = model.usage()
    assert [row["request_id"] for row in result["requests"]] == [1, 2]
    assert result["calls"] == 2 and result["completed"] == result["failed"] == 1
    assert result["reported_tokens"] == 27
    first, last = result["requests"]
    assert first["transport_failures"] == {"HTTP_401": 1} and last["transport_failures"] == {}
    for row in result["requests"]:
        assert row["transport_attempts"] == 1
        assert row["elapsed_seconds"] >= row["transport_seconds"] >= 0
    assert "private-" not in json.dumps(result)
    assert wire == []


def test_inner_retries_and_outer_backoff_are_measured_separately(wire, monkeypatch):
    steps = iter([error(503), error(503), error(503), TimeoutError(), answer(), answer()])

    def respond(request, timeout):
        result = next(steps)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(tinyagent, "urlopen", respond)
    model = CompanyModel(MODEL)
    assert model.choose("private-prompt") == "ok"
    assert model.choose("next") == "ok"
    row, other = model.usage()["requests"]
    assert "request_id" not in row
    assert wire == [1, 2, 60, 1]
    assert row["backoff_seconds"] == [60] and row["transport_backoff_seconds"] == 4
    assert row["transport_attempts"] == 5 and row["stream_attempts"] == 1
    assert row["transport_failures"] == {"HTTP_503": 3, "TimeoutError": 1}
    assert other["transport_attempts"] == 1 and other["stream_attempts"] == 0
    assert other["transport_failures"] == {} and other["transport_backoff_seconds"] == 0
    assert model.usage()["reported_tokens"] == 54
    assert "private-" not in json.dumps(model.usage())


def test_rejected_completion_is_distinct_from_transport_failure(wire, monkeypatch):
    monkeypatch.setattr(tinyagent, "urlopen", lambda *args, **kwargs: answer(4097))
    model = CompanyModel(MODEL)
    with pytest.raises(ValueError, match="completion token count"):
        model.choose("private-prompt")
    [row] = model.usage()["requests"]
    assert row["status"] == "failed" and row["reason"] == "invalid_completion_usage"
    assert row["transport_attempts"] == 1 and row["transport_failures"] == {}
    assert row["elapsed_seconds"] >= row["transport_seconds"] >= 0
    assert wire == []


def test_peak_and_busy_time_exclude_queued_work_and_touching_intervals():
    timings = dict(
        elapsed=10,
        model=[
            dict(kind="assistant", queued=1, start=4, end=7),
            dict(kind="employee", queued=0, start=1, end=4),
            dict(kind="employee", queued=0, start=3, end=5),
            dict(kind="assistant", queued=0, start=4, end=4),
            dict(kind="employee_review", queued=8, start=8, end=9),
        ],
        tools=[dict(start=4, end=4), dict(start=5, end=5.5)],
        employees=[dict(start=0, end=8), dict(start=0, end=9)],
    )
    request = dict(
        transport_attempts=2,
        stream_attempts=1,
        transport_seconds=1.25,
        transport_backoff_seconds=1,
        backoff_seconds=[60],
    )
    report = summary(timings, {"requests": [request, {}]})
    assert report["elapsed_seconds"] == 10
    assert report["model_peak_concurrency"] == 2 and report["model_busy_seconds"] == 7
    assert report["model"] == dict(count=5, total_seconds=9, p50_seconds=2, p95_seconds=3)
    assert report["stages"]["assistant"]["p50_seconds"] == 1.5
    assert report["queue"]["total_seconds"] == 11
    assert report["tools"]["total_seconds"] == 0.5
    assert report["employees"]["total_seconds"] == 17
    assert report["transport"] == dict(
        measured_requests=1,
        attempts=2,
        stream_attempts=1,
        wire_seconds=1.25,
        inner_backoff_seconds=1,
        outer_backoff_seconds=60,
    )


def test_empty_clock_and_invalid_intervals():
    empty = dict(elapsed=0, model=[], tools=[], employees=[])
    result = summary(empty, {})
    assert result["model_peak_concurrency"] == result["model_busy_seconds"] == 0
    assert result["stages"]["employee"]["p95_seconds"] is None
    assert result["transport"]["measured_requests"] == 0
    with pytest.raises(ValueError, match="model timing"):
        summary(dict(empty, model=[dict(queued=1, start=0, end=0)]), {})
    with pytest.raises(ValueError, match="tools timing"):
        summary(dict(empty, tools=[dict(start=0, end=float("nan"))]), {})
