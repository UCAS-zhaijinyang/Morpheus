"""Offline checks for the parallel calendar worker, metering and resume."""

import json
from pathlib import Path
import sys
from threading import Barrier, Event
from types import SimpleNamespace

import pytest
from illustrated_agents import Response

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from morpheus.enterprise import tools, run
from morpheus.enterprise.batch import CalendarBatch, publish
from scripts import generate_calendar_batch as launch
from scripts.calendar_progress import collect, render


def calendar(tmp_path, monkeypatch):
    monkeypatch.setenv("MORPHEUS_HARNESS_STUB", "0")
    r = tmp_path / "generated_members"
    d = tmp_path / "init_schedule/week_1"
    d.mkdir(parents=True)
    r.mkdir()
    for i, u in enumerate("abc"):
        (r / (u + ".jsonc")).write_text(
            json.dumps(dict(id=u, department="product" if u != "b" else "sales"))
        )
        (d / f"{u}_week_1_Monday.json").write_text(
            json.dumps(
                [dict(Time=f"10:{i * 10:02d}", Activity="Draft the report for review.")]
            )
        )
    return run.parser().parse_args(
        [
            "--week",
            "1",
            "--date",
            "Monday",
            "--industry",
            "internet",
            "--profile-dir",
            str(r),
            "--schedule-dir",
            str(d.parent),
            "--output-dir",
            str(tmp_path / "runs"),
            "--schedule-mode",
            "coordinated",
        ]
    )


@pytest.mark.parametrize("at_limit", [False, True])
def test_retry_invalid_report_only_without_reissuing_tools(
    tmp_path, monkeypatch, at_limit
):
    args = calendar(tmp_path, monkeypatch)
    args.tool_budget = 1 if at_limit else 20
    cache = tmp_path / "checkpoints"
    counts = []

    class Model:
        def __init__(self, model, *, max_tokens):
            self.turn = 0

        def generate(self, messages, tools=None):
            self.turn += 1
            counts.append(self.turn)
            call = dict(
                id="lookup",
                type="function",
                function=dict(name="read_inbox", arguments="{}"),
            )
            assert "bogus" not in json.dumps(messages)
            if self.turn == 1:
                assert tools
                return Response(content="", tool_call=call)
            assert [m["role"] for m in messages].count("tool") == 1
            if self.turn == 2:
                assert bool(tools) != at_limit
                return Response(content="<｜DSML｜ bogus>")
            assert tools is None and messages[-1]["role"] == "user"
            if self.turn == 3:
                return Response(content="", tool_call=call)
            return Response(content="No messages were found.")

    monkeypatch.setattr(tools, "DeepSeekModel", Model)
    saved, meta = run.simulate(args, batch=CalendarBatch(cache, 2))
    assert meta["committed"] == 3 and len(counts) == 12
    events = (saved / "public/events.jsonl").read_text()
    assert "bogus" not in events and events.count("No messages were found.") == 3
    assert sum(json.loads(e)["action"] == "call" for e in events.splitlines()) == 3
    rows = (saved / "private/decisions.jsonl").read_text().splitlines()[1:]
    assert all(len(json.loads(row)["calls"]) == 4 and "bogus" in row for row in rows)
    replay, _ = run.simulate(args, batch=CalendarBatch(cache, 6, replay_only=True))
    assert (replay / "public/events.jsonl").read_text() == events
    checks = (saved / "private/execution.jsonl").read_text()
    assert checks == (replay / "private/execution.jsonl").read_text()
    assert "report_retries" not in events and "stopped_before_request" not in events
    rows = [json.loads(line) for line in checks.splitlines()]
    assert len(rows) == meta["committed"]
    assert all(r["report_retries"] == 2 and r["calls"] == 1 for r in rows)
    assert {r["ending"] for r in rows} == {
        "tool_budget" if at_limit else "report_repair"
    }
    assert len(counts) == 12


def test_six_workers_refill_beyond_busy_project_and_preserve_project_state(
    tmp_path, monkeypatch
):
    args = calendar(tmp_path, monkeypatch)
    # The first 19 slots belong to just one project. A slow first activity
    # must not keep the five other ready projects or their successors idle.
    for n, u in enumerate("abcdefg"):
        (args.profile_dir / f"{u}.jsonc").write_text(
            json.dumps(dict(id=u, department="b" if u == "g" else u))
        )
        times = [f"10:{i:02}" for i in range(19)] if u == "a" else [f"11:0{n}"]
        (args.schedule_dir / f"week_1/{u}_week_1_Monday.json").write_text(
            json.dumps([dict(Time=t, Activity="Review the report.") for t in times])
        )
    first_wave = Barrier(6, timeout=6)
    second_wave = Event()
    started = []

    class Model:
        def __init__(self, model, *, max_tokens):
            pass

        def generate(self, messages, tools=None):
            req = next(
                json.loads(m["content"]) for m in messages if m["role"] == "user"
            )
            user = req["employee"]
            results = [
                json.loads(m["content"]) for m in messages if m["role"] == "tool"
            ]
            if not results:
                started.append(user)
                if user != "g" and started.count(user) == 1:
                    first_wave.wait()
                    if user == "a":
                        assert second_wave.wait(6)
                if user not in {"b", "g"}:
                    return Response(content="Reviewed.")
                name = "send_mail" if user == "b" else "read_inbox"
                params = (
                    {}
                    if user == "g"
                    else dict(
                        resource=req["context"]["agenda"]["resources"][0],
                        recipient="g",
                        text="For review.",
                    )
                )
                return Response(
                    content="",
                    tool_call=dict(
                        id="mail",
                        type="function",
                        function=dict(name=name, arguments=json.dumps(params)),
                    ),
                )
            if user == "g":
                assert results[0]["messages"][0]["sender"] == "b"
                second_wave.set()
            return Response(content="Reviewed.")

    monkeypatch.setattr(tools, "DeepSeekModel", Model)
    cache = tmp_path / "checkpoints"
    saved, meta = run.simulate(args, batch=CalendarBatch(cache, 6))
    assert meta["committed"] == len(started) == 25
    assert meta["invalidated"] == 0
    replay, _ = run.simulate(args, batch=CalendarBatch(cache, 1, replay_only=True))
    for path in ("public/events.jsonl", "public/person_agent_day.jsonl"):
        assert (saved / path).read_bytes() == (replay / path).read_bytes()


def test_batch_rechecks_a_cross_project_delivery_before_committing(
    tmp_path, monkeypatch
):
    args = calendar(tmp_path, monkeypatch)
    cache = tmp_path / "checkpoints"
    barrier = Barrier(2, timeout=8)
    starts = []

    class Model:
        def __init__(self, model, *, max_tokens):
            pass

        def generate(self, messages, tools=None):
            req = next(
                json.loads(m["content"]) for m in messages if m["role"] == "user"
            )
            user = req["employee"]
            results = [
                json.loads(m["content"]) for m in messages if m["role"] == "tool"
            ]
            if not results:
                starts.append(user)
                if user in ("a", "b") and starts.count(user) == 1:
                    barrier.wait()
                if user == "c":
                    return Response(content="Prepared.")
                name = "send_mail" if user == "a" else "read_inbox"
                params = (
                    dict(
                        resource=req["context"]["agenda"]["resources"][0],
                        text="For review.",
                        recipient="b",
                    )
                    if user == "a"
                    else {}
                )
                return Response(
                    content="",
                    tool_call=dict(
                        id="one",
                        type="function",
                        function=dict(name=name, arguments=json.dumps(params)),
                    ),
                )
            return Response(
                content="Received."
                if results[0].get("messages")
                else "No mail observed."
            )

    monkeypatch.setattr(tools, "DeepSeekModel", Model)
    saved, summary = run.simulate(args, batch=CalendarBatch(cache, 2))
    assert summary["committed"] == summary["written_days"] == 3
    assert summary["invalidated"] == 1
    assert starts.count("a") == 1 and starts.count("b") == 2 and starts.count("c") == 1
    events = [
        json.loads(e) for e in (saved / "public/events.jsonl").read_text().splitlines()
    ]
    assert [e["ref"] for e in events] == [f"E{i + 1}" for i in range(len(events))]
    assert (
        len(
            [
                e
                for e in events
                if e["action"] == "result" and e["service"] == "send_mail"
            ]
        )
        == 1
    )
    assert (
        next(
            e
            for e in events
            if e["action"] == "answer" and e["trace"]["employee_id"] == "b"
        )["data"]["text"]
        == "Received."
    )
    monkeypatch.setattr(
        Model, "generate", lambda *a, **k: pytest.fail("replay reached the provider")
    )
    replay, check = run.simulate(args, batch=CalendarBatch(cache, 6, replay_only=True))
    assert check["reused_activities"] == 3
    for path in (
        "public/events.jsonl",
        "public/person_agent_day.jsonl",
        "private/decisions.jsonl",
        "private/outcomes.jsonl",
    ):
        assert (saved / path).read_bytes() == (replay / path).read_bytes()
    args.seed += 1
    with pytest.raises(ValueError, match="Batch inputs"):
        run.simulate(args, batch=CalendarBatch(cache, 6, replay_only=True))


def test_job_must_not_use_a_missing_or_broken_checkpoint(tmp_path, monkeypatch):
    args = calendar(tmp_path, monkeypatch)
    cache = tmp_path / "checkpoints"
    monkeypatch.setattr(
        tools, "DeepSeekModel", lambda model, *, max_tokens: tools.OfflineModel()
    )
    with pytest.raises(ValueError, match="identity"):
        run.simulate(args, batch=CalendarBatch(cache, 2, replay_only=True))
    original, meta = run.simulate(args, batch=CalendarBatch(cache))
    assert (
        meta["status"] == "completed" and (original / "public/employee.csv").is_file()
    )
    path = cache / "day_00/D0T1.json"
    row = json.loads(path.read_text())
    row["calls"][0]["value"]["content"] = "corrupt"
    publish(path, row)
    with pytest.raises(ValueError, match="Invalid batch checkpoint"):
        run.simulate(args, batch=CalendarBatch(cache, 2, replay_only=True))
    path.unlink()
    with pytest.raises(ValueError, match="Missing completed"):
        run.simulate(args, batch=CalendarBatch(cache, 2, replay_only=True))
    _, meta = run.simulate(args, batch=CalendarBatch(cache, 2))
    assert meta["reused_activities"] == 2 and meta["committed"] == 3


def test_shared_budget_reserves_all_inflight_calls_and_page_shows_pause(tmp_path):
    launch.init(tmp_path)
    publish(tmp_path / "budget.json", dict(usd=1.0))
    publish(
        tmp_path / "settings.json",
        dict(
            model=launch.PRIMARY,
            backend=launch.BACKEND,
            reasoning_effort="low",
            created=1,
            workers=6,
            calendars={
                org: dict(activities=20000, person_days=5000) for org in launch.SCENES
            },
        ),
    )
    req = dict(messages=[], max_tokens=32768)
    tokens = [
        (org, launch.reserve(tmp_path, org, req))
        for org in launch.SCENES
        for i in range(6)
    ]
    publish(tmp_path / "budget.json", dict(usd=0.5))
    with pytest.raises(launch.Pause):
        launch.reserve(tmp_path, "finance", req)
    for org, token in tokens:
        assert launch.finish(
            tmp_path,
            org,
            token,
            200,
            launch.BACKEND,
            dict(
                prompt_tokens=150,
                completion_tokens=100,
                prompt_cache_hit_tokens=50,
                total_tokens=250,
            ),
            None,
        )
    stats = collect(tmp_path)
    assert stats["totals"]["responses"] == 18 and stats["totals"]["peak"] == 18
    assert (
        stats["totals"]["estimate"] < stats["totals"]["charged"]
        and stats["totals"]["reserved"] < 1e-6
    )
    assert stats["totals"]["written_days"] == 0
    assert "触发本地费用保护" in render(stats)
    assert not any(
        k in render(stats) for k in ("Authorization", "reasoning_content", "Bearer ")
    )


def test_dashboard_counts_request_overlap_and_excludes_failed_workers(
    tmp_path, monkeypatch
):
    import os
    from scripts import calendar_progress

    launch.init(tmp_path)
    publish(
        tmp_path / "settings.json",
        dict(
            model=launch.PRIMARY,
            backend=launch.BACKEND,
            reasoning_effort="low",
            created=1,
            workers=6,
            calendars={
                org: dict(activities=20000, person_days=5000) for org in launch.SCENES
            },
        ),
    )
    (tmp_path / "finance").mkdir()
    publish(tmp_path / "finance/state.json", dict(status="failed", pid=os.getpid()))
    with launch.connect(tmp_path) as db:
        db.executemany(
            "INSERT INTO calls(company, started, finished) VALUES ('internet', ?, ?)",
            [(5, 25), (30, 70), (55, 100), (80, None), (110, 120)],
        )
    monkeypatch.setattr(calendar_progress.time, "time", lambda: 100)
    stats = collect(tmp_path)
    assert not stats["scenes"]["finance"]["active"]
    assert stats["scenes"]["internet"]["mean_inflight_60s"] == pytest.approx(95 / 60)
    assert "1.58 / 6" in render(stats)


def test_rejects_unreviewed_schedule_and_stub_batch(tmp_path, monkeypatch):
    args = calendar(tmp_path, monkeypatch)
    args.agent_backend = "symbolic"
    with pytest.raises(ValueError, match="live"):
        run.simulate(args, batch=CalendarBatch(tmp_path / "cache"))
    with pytest.raises(ValueError, match="one to six"):
        CalendarBatch(tmp_path, 7)
    with pytest.raises(ValueError, match="reviewed calendar"):
        launch.prepare_run(
            SimpleNamespace(output=tmp_path, review=None, schedules=None, resume=False)
        )


def test_dashboard_http_exposes_only_progress_files(tmp_path):
    import http.client
    from threading import Thread

    from scripts.calendar_progress import dashboard_server

    (tmp_path / "progress.html").write_text("live")
    (tmp_path / "progress.json").write_text("{}")
    (tmp_path / "settings.json").write_text("restricted")
    with dashboard_server(tmp_path, 0) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:

            def fetch(path, method="GET", headers=None):
                conn = http.client.HTTPConnection(*server.server_address, timeout=3)
                try:
                    conn.request(method, path, headers=headers or {})
                    r = conn.getresponse()
                    return r.status, r.read(), r.getheader("Cache-Control")
                finally:
                    conn.close()

            assert fetch("/") == (200, b"live", "no-store")
            assert fetch("/progress.json")[1] == b"{}"
            assert fetch("/progress.html", "HEAD") == (200, b"", "no-store")
            assert fetch("/settings.json")[0] == 404
            assert fetch("/../settings.json")[0] == 404
            assert fetch("/", headers={"Host": "example.invalid"})[0] == 403
            (tmp_path / "progress.json").unlink()
            (tmp_path / "progress.json").symlink_to("settings.json")
            assert fetch("/progress.json")[0] == 503
        finally:
            server.shutdown()
            thread.join(timeout=3)


@pytest.mark.parametrize("cap", [1024, 4096, 32768])
def test_meter_and_replay_bind_the_same_effective_output_cap(tmp_path, cap):
    from io import StringIO
    from morpheus.enterprise.checkpoint import Tape

    class Model:
        max_tokens = 32768

        def generate(self, messages, tools=None, **kw):
            return Response(content="Done.")

    messages = [
        {"role": "system", "content": "Summarize."},
        {"role": "assistant", "content": "", "reasoning_content": "private"},
    ]
    launch.init(tmp_path)
    publish(tmp_path / "budget.json", dict(usd=None))
    tape = Tape.activity(StringIO()).begin("activity", Model())
    kwargs = {} if cap == Model.max_tokens else dict(max_tokens=cap)
    tape.generate(messages, **kwargs)
    token = launch.reserve(tmp_path, "finance", dict(messages=messages, max_tokens=cap))
    with launch.contextlib.closing(launch.connect(tmp_path)) as db:
        (key,) = db.execute(
            "select request_hash from calls where id=?", (token[0],)
        ).fetchone()
    assert tape.calls[0]["key"] == key
    assert launch.request_key(messages, None, cap + 1) != key
    messages[-1].pop("reasoning_content")
    assert launch.request_key(messages, None, cap) == key


def test_batch_uses_the_recorded_activity_budget(tmp_path):
    from morpheus.enterprise import DEFAULT_TOOL_BUDGET

    assert DEFAULT_TOOL_BUDGET == 24
    settings = dict(
        schedules=str(tmp_path), calendars={"ai": dict(directory=str(tmp_path))}
    )
    for budget in (DEFAULT_TOOL_BUDGET, 7):
        settings["tool_budget"] = budget
        settings["activity_output_limit"] = 4096
        args = launch.args_for(tmp_path, "ai", settings)
        assert args.tool_budget == budget and args.activity_output_limit == 4096


@pytest.mark.parametrize(
    "usage",
    [
        ["unexpected"],
        dict(
            prompt_tokens=1,
            completion_tokens=1,
            total_tokens=2,
            prompt_tokens_details=123,
        ),
        dict(prompt_tokens=True, completion_tokens=1, total_tokens=2),
    ],
)
def test_invalid_usage_settles_reservation_as_unknown(tmp_path, usage):
    launch.init(tmp_path)
    publish(tmp_path / "budget.json", dict(usd=None))
    token = launch.reserve(tmp_path, "ai", dict(messages=[], max_tokens=8192))
    assert not launch.finish(tmp_path, "ai", token, 200, launch.BACKEND, usage, None)
    with launch.contextlib.closing(launch.connect(tmp_path)) as db:
        row = db.execute(
            "SELECT inflight, reserved, errors, charged FROM totals WHERE company='ai'"
        ).fetchone()
    assert row == (0, 0, 1, token[1])


def test_batch_resume_keeps_original_output_limit(tmp_path):
    publish(
        tmp_path / "settings.json",
        dict(
            work_context=launch.WORK_CONTEXT,
            activity_output_limit=4096,
        ),
    )
    args = SimpleNamespace(
        output=tmp_path, resume=True, activity_output_limit=None, limit_usd=None
    )
    launch.prepare_run(args)
    args.activity_output_limit = 8192
    with pytest.raises(ValueError, match="output limit"):
        launch.prepare_run(args)
    assert launch.read(tmp_path / "settings.json")["activity_output_limit"] == 4096
