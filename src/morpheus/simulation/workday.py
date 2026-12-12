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


def assign_workday_times(records, seed: str) -> None:
    """Rewrite event clocks for one employee-day. Schedule clocks stay put."""
    groups = []
    floors = []
    for record in records:
        groups.append([
            event for event in record.get("events") or []
            if event.get("event_type") != "employee_activity"
        ])
        floors.append(_schedule_minute(record))
    previous = _SHIFT_START
    last = len(groups) - 1
    for index, group in enumerate(groups):
        if not group:
            continue
        start = max(floors[index], previous, _SHIFT_START)
        burst = _burst_length(len(group))
        if index < last:
            nxt = floors[index + 1]
            end = min(start + burst, max(start + 1, nxt - 1))
        else:
            end = start + burst
        end = min(end, _OVERTIME_END - 1)
        logons = [event for event in group if _is_logon(event)]
        logoffs = [event for event in group if _is_logoff(event)]
        middle = [event for event in group if event not in logons and event not in logoffs]
        logoff_at = end
        if index == last and logoffs:
            overtime = min(45, max(10, len(group) // 2))
            logoff_at = min(_OVERTIME_END - 1, max(end, _NOMINAL_END) + overtime)
        cursor = start
        for offset, event in enumerate(logons):
            minute = min(start + int(_unit(f"{seed}:{index}:in:{offset}") * 8), end)
            minute = max(minute, cursor)
            event["sim_time"] = _clock_text(minute)
            cursor = minute
        if middle:
            span = max(end - cursor, 1)
            step = span / len(middle)
            for offset, event in enumerate(middle):
                minute = min(end, cursor + int((offset + 0.5) * step))
                minute = max(minute, cursor)
                event["sim_time"] = _clock_text(minute)
                cursor = minute
        for offset, event in enumerate(logoffs):
            minute = logoff_at if index == last else end
            minute = max(minute, cursor)
            minute = min(minute, _OVERTIME_END - 1)
            jitter = int(_unit(f"{seed}:{index}:out:{offset}") * 6)
            event["sim_time"] = _clock_text(min(minute + jitter, _OVERTIME_END - 1))
            cursor = minute
        # The event clock is assigned after the activity recorder creates its
        # canonical tags. Keep the trace-specific timestamp in sync with the
        # final persisted event time.
        for event in group:
            trace_tag = event.get("trace_tag")
            if isinstance(trace_tag, dict):
                trace_tag["sim_time"] = event.get("sim_time")
        previous = cursor
