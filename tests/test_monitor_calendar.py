"""No network or real workers: monitor transitions and the recovery boundary."""

import json
import os
from types import SimpleNamespace

import pytest

from scripts import generate_calendar_batch as controller
from scripts import monitor_calendar as monitor

write = controller.publish
MODEL = "glm-5.3-flash"


def batch(root, now=1000):
    cp = root / "internet/checkpoints"
    cp.mkdir(parents=True)
    write(cp / "identity.json", {"protocol": "calendar-ordered-v1"})
    write(cp / "progress.json", dict(committed=441, written_days=100, updated=now))
    write(root / "settings.json", dict(model=root.name))
    write(root / "controller.json", dict(running=True, pid=os.getpid()))
    write(
        root / "internet/state.json",
        dict(status="generating", pid=os.getpid(), updated=now),
    )
    write(root / "progress.json", dict(updated=now))
    controller.init(root, ("internet",))
    return root


def fail(root, when=1000, error="RelayUnavailable"):
    write(
        root / "controller.json",
        dict(running=False, results={"internet": 1}, finished=when),
    )
    write(
        root / "internet/state.json", dict(status="failed", error=error, updated=when)
    )


def test_long_active_generation_is_not_a_dead_worker(tmp_path):
    root = batch(tmp_path / MODEL)
    write(root / "progress.json", dict(updated=1800))
    with controller.contextlib.closing(controller.connect(root)) as db, db:
        db.execute("update totals set latest=1790,inflight=1")
    assert monitor.inspect_batch(root, 1800)["status"] == "waiting_reply"
    with controller.contextlib.closing(controller.connect(root)) as db, db:
        db.execute("update totals set latest=1010")
    assert monitor.inspect_batch(root, 1800)["status"] == "stalled"
    assert monitor.inspect_batch(root, 1900)["status"] == "dashboard_stale"


def test_pending_proposals_are_separate_from_progress(tmp_path):
    root = batch(tmp_path / MODEL)
    cp = root / "internet/checkpoints"
    for ordinal in (0, 1):
        folder = cp / f"day_{ordinal:02d}"
        folder.mkdir()
        write(folder / f"D{ordinal}T0.json", {})
    write(folder / ".D1T2.json.tmp", {})
    write(cp / "progress.json", dict(committed=1, written_days=0, updated=1000))
    item = monitor.inspect_batch(root, 1001)
    assert (item["committed"], item["pending"], item["written_days"]) == (1, 1, 0)
    write(folder / "D1T1.json", {})
    os.utime(folder, (1100, 1100))
    assert monitor.inspect_batch(root, 1002)["pending"] == 2
    write(cp / "progress.json", dict(committed=3, written_days=0, updated=1003))
    assert monitor.inspect_batch(root, 1004)["pending"] == 0
    write(cp / "progress.json", dict(committed=1, recover_until=2, updated=1005))
    state = monitor.inspect_batch(root, 1006)
    assert state["status"] == "recovering" and state["pending"] == 1


def test_certificate_recovery_waits_without_spending_restart_slots(tmp_path, monkeypatch):
    root = batch(tmp_path / MODEL)
    fail(root, error="RelayCertificateError")
    calls = []
    monkeypatch.setattr(monitor, "restart", lambda *args: calls.append(args) or 99)
    checks = iter([False, False, True])
    monkeypatch.setattr(monitor, "relay_tls_ready", lambda: next(checks))
    for now in [1201, 1216]:
        item = monitor.inspect_batch(root, now)
        monitor.recover(root, now, item)
        assert item["status"] == "waiting_tls" and not calls
        assert not (root / "transport-recoveries.json").exists()
    monitor.recover(root, 1231, monitor.inspect_batch(root, 1231))
    assert calls == [(root, 1000)]
    monitor.recover(root, 1246, monitor.inspect_batch(root, 1246))
    assert len(calls) == 1


def test_tls_probe_does_not_send_an_http_request(monkeypatch):
    from ssl import SSLCertVerificationError

    attempts = []

    class Connection:
        def __init__(self, host, timeout):
            assert host == "modelflare.dev" and timeout == 5

        def connect(self):
            attempts.append("connect")
            raise SSLCertVerificationError()

        def close(self):
            attempts.append("close")

    monkeypatch.setattr(monitor, "HTTPSConnection", Connection)
    assert not monitor.relay_tls_ready()
    assert attempts == ["connect", "close"]


def test_transport_drain_is_not_a_stopped_controller(tmp_path, monkeypatch):
    root = batch(tmp_path / MODEL)
    write(root / "progress.json", dict(updated=1500))
    write(
        root / "internet/state.json",
        dict(status="draining", error="RelayUnavailable", pid=os.getpid(), updated=1200),
    )
    monkeypatch.setattr(monitor, "restart", lambda *_: pytest.fail("already running"))
    current = monitor.inspect_batch(root, 1500)
    monitor.recover(root, 1500, current)
    assert current["status"] == "draining"
    assert controller.transport_failure(root, MODEL) is None
    write(root / "progress.json", dict(updated=1900))
    assert monitor.inspect_batch(root, 1900)["status"] == "stalled"


def test_mac_recovery_keeps_only_the_replacement_controller_awake(tmp_path, monkeypatch):
    commands = []

    def launch(argv, **kwargs):
        commands.append(argv)
        return SimpleNamespace(pid=5678)

    monkeypatch.setattr(monitor.sys, "platform", "darwin")
    monkeypatch.setattr(monitor.subprocess, "Popen", launch)
    assert monitor.restart(tmp_path, 999) == 5678
    assert commands[0][-2:] == ["--recover-transport", "999"]
    assert commands[1] == ["/usr/bin/caffeinate", "-i", "-w", "5678"]


@pytest.mark.parametrize("flag", ["PAUSED", "STOP"])
def test_monitor_cannot_override_stop_or_pause(tmp_path, flag):
    root = batch(tmp_path / MODEL)
    fail(root)
    assert controller.transport_failure(root, MODEL) == 1000
    write(root / flag, dict(reason="relay_model"))
    assert monitor.inspect_batch(root, 1201)["status"] == "paused"
    args = SimpleNamespace(output=root, model=MODEL, recover_transport=1000)
    with pytest.raises(controller.Pause):
        controller.supervise(args)
    assert (root / flag).exists()
    assert controller.read(root / "controller.json")["running"] is False


def test_transport_guard_never_claims_a_different_run(tmp_path):
    root = batch(tmp_path / MODEL)
    fail(root, 1001)
    args = SimpleNamespace(output=root, model=MODEL, recover_transport=1000)
    with pytest.raises(controller.Pause):
        controller.supervise(args)
    fail(root, 1000, "RuntimeError")
    with pytest.raises(controller.Pause):
        controller.supervise(args)
    assert not (root / "transport-recoveries.json").exists()


def test_only_network_exit_is_restarted_and_attempts_survive_monitor_restart(
    tmp_path, monkeypatch
):
    root = batch(tmp_path / MODEL)
    calls = []
    monkeypatch.setattr(monitor, "restart", lambda path, when: calls.append(when) or 99)
    fail(root)
    item = monitor.inspect_batch(root, 1010)
    monitor.recover(root, 1010, item)
    assert item["status"] == "cooldown" and calls == []
    for i in range(3):
        when = 1000 + i * 500
        fail(root, when)
        for _ in range(2):
            monitor.recover(root, when + 121, monitor.inspect_batch(root, when + 121))
    assert calls == [1000, 1500]
    assert len(controller.read(root / "transport-recoveries.json")["attempts"]) == 2


def test_two_batches_alert_on_change_only_and_monitor_past_pause(tmp_path, monkeypatch):
    monkeypatch.setattr(monitor.time, "time", lambda: 1000)
    notices = []
    monkeypatch.setattr(monitor, "notify", lambda *args: notices.append(args))
    for m in monitor.DEFAULT_MODELS:
        batch(tmp_path / m)
    root = tmp_path / MODEL
    write(root / "PAUSED", dict(reason="relay_error_event"))
    for _ in range(2):
        assert not monitor.tick(tmp_path, auto=True, alerts=True)
    assert notices == [(MODEL, "paused")]
    states = controller.read(tmp_path / "monitor.json")["models"]
    assert states[MODEL]["reason"] == "relay_error_event"
    assert states["gpt-6-luna"]["status"] == "generating"
    assert (root / "PAUSED").exists()
    (root / "PAUSED").unlink()
    for m in monitor.DEFAULT_MODELS:
        write(tmp_path / m / "internet/state.json", dict(status="completed"))
    assert monitor.tick(tmp_path)
    events = [
        json.loads(row)
        for row in (tmp_path / "monitor-events.jsonl").read_text().splitlines()
    ]
    assert len(events) == 4 and events[-1]["status"] == "completed"


def test_replaced_model_is_never_recovered_or_counted(tmp_path, monkeypatch):
    monkeypatch.setattr(monitor.time, "time", lambda: 1400)
    monkeypatch.setattr(monitor, "restart", lambda *_: pytest.fail("retired batch"))
    fail(batch(tmp_path / MODEL))
    active = ("gemini-3.5-flash-lite", "gpt-6-luna")
    for model in active:
        root = batch(tmp_path / model, now=1400)
        write(root / "internet/state.json", dict(status="completed"))
    assert monitor.tick(tmp_path, auto=True, selected=active)
    assert tuple(controller.read(tmp_path / "monitor.json")["models"]) == active
    assert not (tmp_path / MODEL / "transport-recoveries.json").exists()


@pytest.mark.parametrize("late_stop", [False, True])
def test_automatic_resume_preserves_budget_and_rechecks_stop_before_launch(
    tmp_path, monkeypatch, late_stop
):
    root = batch(tmp_path / MODEL)
    fail(root)
    write(root / "budget.json", dict(usd=3.5))
    write(
        root / "settings.json",
        dict(
            model=MODEL,
            backend=MODEL,
            work_context=controller.WORK_CONTEXT,
            activity_output_limit=12288,
            price=controller.EXTERNAL_RATES[MODEL],
            calendars={"internet": {}},
        ),
    )
    old = controller.prepare_run

    def prepare(args):
        old(args)
        if late_stop:
            (root / "STOP").touch()

    monkeypatch.setattr(controller, "prepare_run", prepare)
    launched = []

    def fake_worker(cmd, **kwargs):
        launched.append(cmd)
        return SimpleNamespace(poll=lambda: 0)

    monkeypatch.setattr(controller.subprocess, "Popen", fake_worker)
    args = SimpleNamespace(
        output=root,
        model=MODEL,
        recover_transport=1000,
        resume=False,
        limit_usd=None,
        activity_output_limit=None,
        prepare_only=False,
    )
    if late_stop:
        with pytest.raises(controller.Pause):
            controller.supervise(args)
        assert (root / "STOP").exists() and not launched
    else:
        assert controller.supervise(args) == 0
        assert len(launched) == 1 and launched[0][-2:] == ["--company", "internet"]
    assert controller.read(root / "budget.json") == dict(usd=3.5)


def gateway_pause(root, category="rate"):
    write(root / "controller.json", dict(running=False, results={"internet": 2}, finished=1000))
    write(root / "internet/state.json", dict(status="paused", error="Pause", updated=999))
    write(
        root / "PAUSED",
        dict(reason="gateway_403", when=996, category=category, request_id=17),
    )
    with controller.contextlib.closing(controller.connect(root)) as db, db:
        db.execute(
            "insert into calls (id,http,error,finished) values (17,403,?,997)",
            ("HTTP403_" + category,),
        )


@pytest.mark.parametrize("category", ["credit", "access", "policy", "unclassified", "other"])
def test_monitor_keeps_non_transient_gateway_failures_paused(tmp_path, monkeypatch, category):
    root = batch(tmp_path / MODEL)
    gateway_pause(root, category)
    monkeypatch.setattr(monitor, "restart", lambda *a, **k: pytest.fail("denial"))
    item = monitor.inspect_batch(root, 1800)
    monitor.recover(root, 1800, item, allow_gateway=True)
    assert item["status"] == "paused" and (root / "PAUSED").exists()
    assert not (root / "transport-recoveries.json").exists()


@pytest.mark.parametrize("category", ["rate", "service"])
def test_temporary_gateway_recovery_checks_cooldown_ledger_and_tls(tmp_path, monkeypatch, category):
    root = batch(tmp_path / MODEL)
    gateway_pause(root, category)
    calls = []
    monkeypatch.setattr(
        monitor, "restart", lambda *a, **k: calls.append((a, k)) or 99
    )
    tls = iter([False, True])
    monkeypatch.setattr(monitor, "relay_tls_ready", lambda: next(tls))
    for now, opt, expected in [
        (1999, False, "paused"),
        (1599, True, "gateway_cooldown"),
        (1601, True, "waiting_tls"),
        (1616, True, "restarting"),
    ]:
        item = monitor.inspect_batch(root, now)
        monitor.recover(root, now, item, allow_gateway=opt)
        assert item["status"] == expected
    monitor.recover(root, 1700, monitor.inspect_batch(root, 1700), allow_gateway=True)
    assert calls == [((root, 1000), {"gateway": True})]
    assert (root / "PAUSED").exists()


@pytest.mark.parametrize("problem", ["stop", "debit", "unsettled", "wrong_id", "ledger", "changed"])
def test_controller_never_claims_an_unverified_or_changed_gateway_pause(tmp_path, problem):
    root = batch(tmp_path / MODEL)
    gateway_pause(root)
    assert controller.temporary_gateway_failure(root, MODEL) == 1000
    if problem == "stop":
        (root / "STOP").touch()
    elif problem in ("debit", "unsettled", "ledger"):
        with controller.contextlib.closing(controller.connect(root)) as db, db:
            if problem == "debit":
                db.execute("insert into calls (id,http,error,finished) values (18,402,'HTTPError',998)")
            elif problem == "unsettled":
                db.execute("insert into calls (id) values (18)")
            else:
                db.execute("update calls set error='HTTP403_credit'")
    else:
        pause = controller.read(root / "PAUSED")
        if problem == "wrong_id":
            pause["request_id"] = 20
        else:
            pause["reason"] = "budget"
        write(root / "PAUSED", pause)
    args = SimpleNamespace(output=root, model=MODEL, recover_gateway=1000)
    with pytest.raises(controller.Pause):
        controller.supervise(args)
    assert (root / "PAUSED").exists()


@pytest.mark.parametrize("interrupt", [False, True])
def test_gateway_launch_rechecks_manual_stop_and_archives_original(tmp_path, monkeypatch, interrupt):
    root = batch(tmp_path / MODEL)
    gateway_pause(root)
    original = (root / "PAUSED").read_bytes()
    write(root / "budget.json", {"usd": 12.5})
    monkeypatch.setattr(controller, "prepare_run", lambda _: (root / "STOP").touch() if interrupt else None)
    launches = []

    def worker(cmd, **kwargs):
        launches.append(cmd)
        return SimpleNamespace(poll=lambda: 0)

    monkeypatch.setattr(controller.subprocess, "Popen", worker)
    args = SimpleNamespace(output=root, model=MODEL, recover_gateway=1000, prepare_only=False)
    write(root / "settings.json", dict(model=MODEL, calendars={"internet": {}}))
    if interrupt:
        with pytest.raises(controller.Pause):
            controller.supervise(args)
        assert (root / "STOP").exists() and (root / "PAUSED").read_bytes() == original
        assert not launches
    else:
        assert controller.supervise(args) == 0
        assert not (root / "PAUSED").exists() and len(launches) == 1
        assert (root / "gateway-pause-1000.json").read_bytes() == original
    assert controller.read(root / "budget.json") == {"usd": 12.5}


def test_replay_space_guard_does_not_spend_a_restart_slot(tmp_path, monkeypatch):
    root = batch(tmp_path / MODEL)
    fail(root)
    run = root / "internet/generation/enterprise-v1-test"
    run.mkdir(parents=True)
    (run / "manifest.json").write_text("{}")
    write(root / "internet/checkpoints/progress.json", {"run": str(run)})
    monkeypatch.setattr(monitor.shutil, "disk_usage", lambda _: SimpleNamespace(free=4 * 1024**3))
    item = monitor.inspect_batch(root, 1800)
    monitor.recover(root, 1800, item)
    assert item["status"] == "waiting_space" and not (root / "transport-recoveries.json").exists()
