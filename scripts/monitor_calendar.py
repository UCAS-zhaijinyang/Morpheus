"""Watch both external batches locally, independently of workers and browser tabs."""

import argparse
import contextlib
import fcntl
from functools import lru_cache
from http.client import HTTPSConnection
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.calendar_progress import alive, read  # noqa: E402
from scripts.generate_calendar_batch import (  # noqa: E402
    EXTERNAL_RATES,
    GATEWAY_COOLDOWN,
    publish,
    temporary_gateway_failure,
    transport_failure,
)

HERE = Path(__file__).resolve().parent
DEFAULT_MODELS = ("glm-5.3-flash", "gpt-6-luna")
INTERVAL = 15
RECOVERY_LIMIT = 2
COOLDOWN = 120
ALERTS = {"paused", "failed", "offline", "unreadable", "stalled", "dashboard_stale", "waiting_space"}


@lru_cache(maxsize=256)
def checkpoint_count(folder, modified_ns):
    """Count published checkpoints by filename. Atomic temporary files are hidden."""
    return sum(
        entry.name.startswith("D") and entry.name.endswith(".json")
        for entry in folder.iterdir()
    )


def pending_count(root, committed):
    """A saved proposal can still fail replay. Do not add it to progress."""
    saved = sum(
        checkpoint_count(folder, folder.stat().st_mtime_ns)
        for folder in (root / "internet/checkpoints").glob("day_[0-9][0-9]")
        if folder.is_dir()
    )
    return max(0, saved - committed)


def inspect_batch(root, now):
    """Never infer a dead worker just from a lagging ordered commit counter."""
    state = read(root / "internet/state.json")
    control = read(root / "controller.json")
    progress = read(root / "internet/checkpoints/progress.json")
    page = read(root / "progress.json")
    status = state["status"]
    pause = read(root / "PAUSED")
    reason = "manual" if (root / "STOP").exists() else pause.get("reason")
    if reason or (root / "PAUSED").exists():
        status = "paused"
    elif status not in ("completed", "paused", "failed"):
        if (
            not alive(state.get("pid"))
            or not control.get("running")
            or not alive(control.get("pid"))
        ):
            status = "offline"
        elif now - page.get("updated", 0) > 60:
            status = "dashboard_stale"
        elif progress.get("committed", 0) < progress.get("recover_until", 0):
            status = "recovering"
        elif status in ("generating", "draining"):
            uri = (root / "meter.sqlite").as_uri() + "?mode=ro"
            with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
                latest, inflight = db.execute(
                    "SELECT latest,inflight FROM totals WHERE company='internet'"
                ).fetchone()
            activity = max(latest or 0, progress.get("updated", 0), state["updated"])
            if now - activity > 600:
                status = "stalled"
            elif status == "generating" and now - progress.get("updated", now) > 300:
                status = "waiting_reply" if inflight else "waiting_commit"
    # Replaying a verified prefix temporarily rewinds the new run's cursor.
    # The archived committed portion is not a queue of uncommitted drafts.
    saved_prefix = max(progress.get("committed", 0), progress.get("recover_until", 0))
    return dict(
        status=status,
        reason=reason,
        committed=progress.get("committed", 0),
        pending=pending_count(root, saved_prefix),
        written_days=progress.get("written_days", 0),
    )


def restart(root, finished, *, gateway=False):
    """The controller verifies the same failure again under its exclusive lock."""
    cmd = [
        sys.executable,
        "-u",
        "-B",
        str(HERE / "generate_calendar_batch.py"),
        str(root),
        "--model",
        root.name,
        "--recover-gateway" if gateway else "--recover-transport",
        str(finished),
    ]
    with (root / "controller.log").open("ab") as log:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    if sys.platform == "darwin":
        # The original idle-sleep assertion expires with the failed controller.
        # Give the new process its own assertion, scoped to its lifetime.
        with contextlib.suppress(OSError):
            subprocess.Popen(
                ["/usr/bin/caffeinate", "-i", "-w", str(proc.pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
    return proc.pid


def relay_tls_ready():
    """Verify the fixed external origin without sending headers or model data."""
    try:
        with contextlib.closing(HTTPSConnection("modelflare.dev", timeout=5)) as conn:
            conn.connect()
        return True
    except OSError:
        return False


def recover(root, now, current, *, allow_gateway=False):
    gateway = allow_gateway and current.get("reason") == "gateway_403"
    if gateway and current["status"] == "paused":
        failure = temporary_gateway_failure(root, root.name)
    elif current["status"] == "failed" and not gateway:
        failure = transport_failure(root, root.name)
    else:
        return
    if not failure:
        return
    path = root / "transport-recoveries.json"
    past = read(path).get("attempts", [])
    if len(past) >= RECOVERY_LIMIT or any(r["failure"] == failure for r in past):
        return
    if now - failure < (GATEWAY_COOLDOWN if gateway else COOLDOWN):
        current["status"] = "gateway_cooldown" if gateway else "cooldown"
        return
    # Replay writes a new output directory, even when all calls are reused.
    run = read(root / "internet/checkpoints/progress.json").get("run")
    if run:
        previous = Path(run)
        if previous.parent != root / "internet/generation" or not previous.is_dir():
            return
        needed = sum(p.stat().st_size for p in previous.rglob("*") if p.is_file())
        if shutil.disk_usage(root).free < needed + 4 * 1024**3:
            current["status"] = "waiting_space"
            return
    if gateway or read(root / "internet/state.json").get("error") == "RelayCertificateError":
        if not relay_tls_ready():
            current["status"] = "waiting_tls"
            return
    # Reserve a slot before launching, so a monitor restart cannot double-spend it.
    past.append(dict(failure=failure, when=now, kind="gateway" if gateway else "transport"))
    publish(path, {"attempts": past})
    current["controller_pid"] = (
        restart(root, failure, gateway=True) if gateway else restart(root, failure)
    )
    current["status"] = "restarting"


def refresh_dashboard(root, now):
    # Fill in only when the dedicated progress process has exited. A separate
    # lock protects against overlapping writers during a controller restart.
    from scripts.calendar_progress import collect, render, write

    if now - read(root / "progress.json").get("updated", 0) < 10:
        return
    with (root / "dashboard.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        data = collect(root)
        write(root / "progress.json", json.dumps(data, ensure_ascii=False))
        write(root / "progress.html", render(data))


def notify(model, status):
    if sys.platform != "darwin":
        return
    # Fixed labels only. No credentials, data or server messages leave the machine.
    message = f"{model} 生成需要检查，请查看本机进度页。"
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        subprocess.run(
            [
                "/usr/bin/osascript",
                "-e",
                f'display notification "{message}" with title "Morpheus · {status}"',
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=4,
        )


def tick(base, *, auto=False, alerts=False, selected=DEFAULT_MODELS, allow_gateway=False):
    now = time.time()
    previous = read(base / "monitor.json").get("models", {})
    models = {}
    for m in selected:
        root = base / m
        try:
            refresh_dashboard(root, now)
            item = inspect_batch(root, now)
            if auto:
                recover(root, now, item, allow_gateway=allow_gateway)
            item["restarts"] = len(
                read(root / "transport-recoveries.json").get("attempts", [])
            )
        except (sqlite3.Error, OSError, ValueError, KeyError, TypeError) as exc:
            item = dict(status="unreadable", error=type(exc).__name__)
        models[m] = item
        old = previous.get(m, {})
        if (item["status"], item.get("reason")) != (
            old.get("status"),
            old.get("reason"),
        ):
            with (base / "monitor-events.jsonl").open("a") as f:
                f.write(json.dumps(dict(when=now, model=m, **item)) + "\n")
            if alerts and item["status"] in ALERTS:
                notify(m, item["status"])
    done = all(r["status"] == "completed" for r in models.values())
    publish(
        base / "monitor.json",
        dict(
            updated=now,
            pid=os.getpid(),
            interval=INTERVAL,
            done=done,
            auto_transport=auto,
            auto_temporary_gateway=auto and allow_gateway,
            models=models,
        ),
    )
    return done


def main():
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument(
        "--models", nargs="+", choices=tuple(EXTERNAL_RATES), default=DEFAULT_MODELS,
        help="Monitor and optionally recover only these batches (default: %(default)s)",
    )
    p.add_argument("--recover-transport", action="store_true")
    p.add_argument(
        "--recover-temporary-gateway", action="store_true",
        help="Also retry verified, temporary rate or service errors after ten minutes",
    )
    p.add_argument(
        "--notify", action="store_true", help="Show local macOS incident notifications"
    )
    a = p.parse_args()
    if a.recover_temporary_gateway and not a.recover_transport:
        p.error("--recover-temporary-gateway requires --recover-transport")
    base = a.root.resolve()
    if len(set(a.models)) != len(a.models):
        p.error("Specify each active model only once")
    for model in a.models:
        if read(base / model / "settings.json").get("model") != model:
            p.error("Expected one existing batch directory per external model")
    with (base / "monitor.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        while not (base / "MONITOR_STOP").exists():
            try:
                if tick(
                    base, auto=a.recover_transport, alerts=a.notify, selected=a.models,
                    allow_gateway=a.recover_temporary_gateway,
                ):
                    break
            except (OSError, ValueError) as exc:
                print(type(exc).__name__, flush=True)
            time.sleep(INTERVAL)


if __name__ == "__main__":
    main()
