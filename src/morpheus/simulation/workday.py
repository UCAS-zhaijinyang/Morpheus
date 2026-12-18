"""Place one day's events on the scheduled blocks, in the order they were recorded.

Work starts at 10:00. Each activity keeps a short run of minutes beginning at
its own scheduled time, so the gaps between blocks stay empty. A sign-in sits
at the front of its block. A sign-off sits at the end, and the last sign-off
of the day may run past 19:00. Tool calls stay inside the same block as the
human action that caused them. The activity record keeps its scheduled clock.
"""

from __future__ import annotations

import hashlib

_SHIFT_START = 10 * 60
_NOMINAL_END = 19 * 60
_OVERTIME_END = 21 * 60


def _clock_text(minute: int) -> str:
    minute = max(0, min(24 * 60 - 1, int(minute)))
    return f"{minute // 60:02d}:{minute % 60:02d}"


def _schedule_minute(record) -> int:
    text = str((record.get("employee") or {}).get("sim_time") or "")
    if len(text) >= 5 and text[2] == ":":
        try:
            return max(_SHIFT_START, int(text[:2]) * 60 + int(text[3:5]))
        except ValueError:
            return _SHIFT_START
    return _SHIFT_START


def _unit(seed: str) -> float:
    digest = hashlib.sha256(seed.encode()).hexdigest()
    return int(digest[:8], 16) / 0x100000000


def _burst_length(count: int) -> int:
    """Minutes of human work plus the agent calls that belong to it."""
    return min(55, max(18, 10 + count))


def _is_logoff(event: dict) -> bool:
    return event.get("event_type") == "session_boundary" and event.get("status") == "logoff"


def _is_logon(event: dict) -> bool:
    return event.get("event_type") == "session_boundary" and event.get("status") != "logoff"


# Only actions that reach the employee or Agent observation stream consume
# simulated time. Simulator annotations, drafts, repeated reads and internal
# planning inherit a timestamp. New audit events are untimed by default.
_TIMED_ACTIONS = frozenset({
    "employee_prompt", "agent_acknowledgment", "agent_tool_call", "agent_tool_result",
    "agent_output", "email_sent", "memory_written", "surface_write", "session_boundary",
})


def _timed(event):
    return (event.get("event_type") in _TIMED_ACTIONS
            and event.get("actor") not in {"scenario_simulator", "simulator"})


def _stamp(event, minute):
    event["sim_time"] = _clock_text(minute)
    trace_tag = event.get("trace_tag")
    if isinstance(trace_tag, dict):
        trace_tag["sim_time"] = event["sim_time"]


def _block_times(actions, start, end, last, seed):
    """Assign minutes in recorded order. Only actual endpoints get boundary jitter."""
    first, stop = 0, len(actions)
    if _is_logon(actions[0]):
        start = min(end, start + int(_unit(f"{seed}:in:0") * 8))
        yield start
        first += 1
    elif actions[0].get("event_type") == "surface_write":
        # The edit journal records the scheduled start, not a later audit step.
        yield start
        first += 1
    if _is_logoff(actions[-1]):
        stop -= 1
    count = stop - first
    for offset in range(count):
        # Use a fixed origin. Advancing it once per offset bunches results at end.
        yield start + (2 * offset + 1) * (end - start) // (2 * count)
    if stop < len(actions):
        if last:
            overtime = min(45, max(10, len(actions) // 2))
            jitter = int(_unit(f"{seed}:out:0") * 6)
            end = min(_OVERTIME_END - 1, max(end, _NOMINAL_END) + overtime + jitter)
        yield end


def assign_workday_times(records, seed: str) -> None:
    """Place one employee-day on its schedule without timing private annotations."""
    groups = []
    floors = []
    for record in records:
        events = [e for e in record.get("events") or [] if e.get("event_type") != "employee_activity"]
        actions = [e for e in events if _timed(e)]
        groups.append((events, actions))
        if actions:
            floors.append(min(_schedule_minute(record), _OVERTIME_END - 1))

    previous = _SHIFT_START
    index = 0
    for events, actions in groups:
        if not actions:
            # Even an entire audit-only block must not change a neighbour's
            # window, sign-off, or deterministic jitter seed.
            for event in events:
                _stamp(event, previous)
            continue
        start = max(floors[index], previous)
        last = index + 1 == len(floors)
        limit = _OVERTIME_END - 1 if last else max(start, floors[index + 1] - 1)
        end = min(start + _burst_length(len(actions)), limit)
        times = _block_times(actions, start, end, last, f"{seed}:{index}")
        previous = start
        for event in events:
            if _timed(event):
                previous = next(times)
            _stamp(event, previous)
        index += 1
