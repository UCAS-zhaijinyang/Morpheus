"""Per-request telemetry shared by the scheduler, model and transport."""

from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from math import ceil, isfinite
from statistics import median
from time import monotonic
from urllib.error import HTTPError


model_request_id: ContextVar[int | None] = ContextVar("model_request_id", default=None)
transport_usage: ContextVar[dict | None] = ContextVar("transport_usage", default=None)
MODEL_STAGES = ("employee", "assistant", "employee_review", "meeting")


@contextmanager
def transport_attempt(streaming):
    """Count every wire attempt, including the ones followed by recovery or rejection."""
    stats = transport_usage.get()
    if stats is None:
        yield
        return
    stats["transport_attempts"] += 1
    stats["stream_attempts"] += int(streaming)
    started = monotonic()
    try:
        yield
    except Exception as exc:
        # Never include the URL, headers, exception text, input or provider response.
        name = f"HTTP_{exc.code}" if isinstance(exc, HTTPError) else type(exc).__name__
        failures = stats["transport_failures"]
        failures[name] = failures.get(name, 0) + 1
        raise
    finally:
        stats["transport_seconds"] += monotonic() - started


def transport_backoff(seconds):
    """Track the scheduled inner retry wait separately from the outer model backoff."""
    stats = transport_usage.get()
    if stats is not None:
        stats["transport_backoff_seconds"] += seconds


def _distribution(values):
    """P50 is the sample median. P95 uses the nearest rank even for short pilots."""
    ordered = sorted(values)
    n = len(ordered)
    return dict(
        count=n,
        total_seconds=round(sum(ordered), 6),
        p50_seconds=round(median(ordered), 6) if n else None,
        p95_seconds=round(ordered[ceil(0.95 * n) - 1], 6) if n else None,
    )


def summary(timings, usage):
    """Summarize completed intervals. Overlapping durations must not be added to wall time."""
    elapsed = timings["elapsed"]
    if not isfinite(elapsed) or elapsed < 0:
        raise ValueError("invalid run duration")
    for kind in ("model", "tools", "employees"):
        for row in timings[kind]:
            queued = row["queued"] if kind == "model" else row["start"]
            if not 0 <= queued <= row["start"] <= row["end"] <= elapsed:
                raise ValueError(f"invalid {kind} timing")

    # Aggregate simultaneous start/end events. Adjacent and zero-length intervals
    # produce no overlap, even when the scheduler rounded timestamps to microseconds.
    stages = {name: [] for name in MODEL_STAGES}
    edges = Counter()
    for row in timings["model"]:
        if row["kind"] not in stages:
            raise ValueError("unknown model stage")
        stages[row["kind"]].append(row["end"] - row["start"])
        edges[row["start"]] += 1
        edges[row["end"]] -= 1
    previous = busy = active = peak = 0
    for moment, change in sorted(edges.items()):
        if active:
            busy += moment - previous
        active += change
        peak = max(peak, active)
        previous = moment

    def durations(name):
        return _distribution(r["end"] - r["start"] for r in timings[name])

    measured = [r for r in usage.get("requests", []) if "transport_attempts" in r]
    return dict(
        elapsed_seconds=elapsed,
        model_peak_concurrency=peak,
        model_busy_seconds=round(busy, 6),
        model=durations("model"),
        stages={
            name: _distribution(rows) for name, rows in stages.items() if rows or name != "meeting"
        },
        queue=_distribution(r["start"] - r["queued"] for r in timings["model"]),
        tools=durations("tools"),
        employees=durations("employees"),
        transport=dict(
            measured_requests=len(measured),
            attempts=sum(r["transport_attempts"] for r in measured),
            stream_attempts=sum(r.get("stream_attempts", 0) for r in measured),
            wire_seconds=round(sum(r.get("transport_seconds", 0) for r in measured), 6),
            inner_backoff_seconds=sum(r.get("transport_backoff_seconds", 0) for r in measured),
            outer_backoff_seconds=sum(sum(r.get("backoff_seconds", [])) for r in measured),
        ),
    )
