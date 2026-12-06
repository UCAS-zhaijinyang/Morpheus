"""Shared constraints for compact, auditable employee schedules."""

from __future__ import annotations

import hashlib
from typing import Any


PLANNING_FIELDS = ("department", "department_head", "planning_protocol")


def planning_source(row: dict[str, Any]) -> dict[str, str]:
    """Copy the recorded organization and planning source of a schedule entry."""
    return {field: row[field] for field in PLANNING_FIELDS if row.get(field)}


def common_planning_source(rows: list[dict[str, Any]]) -> dict[str, str]:
    """Return values shared by every schedule row, without guessing missing facts."""
    if not rows:
        return {}
    return {
        field: value for field, value in planning_source(rows[0]).items()
        if all(row.get(field) == value for row in rows)
    }


def _is_attack(entry: dict[str, Any]) -> bool:
    value = entry.get("Attack", False)
    return value is True or str(value).strip().lower() == "true"


def compact_schedule_entries(
    schedule: list[dict[str, Any]],
    max_entries: int = 4,
) -> list[dict[str, Any]]:
    """Merge overflow entries while preserving their order and content."""

    valid_entries = [entry for entry in schedule if isinstance(entry, dict)]
    if max_entries < 1 or len(valid_entries) <= max_entries:
        return valid_entries

    buckets: list[list[dict[str, Any]]] = [[] for _ in range(max_entries)]
    for index, entry in enumerate(valid_entries):
        bucket_index = min(index * max_entries // len(valid_entries), max_entries - 1)
        buckets[bucket_index].append(entry)

    compacted = []
    for bucket in buckets:
        if not bucket:
            continue
        merged = dict(bucket[0])
        activities = [str(item.get("Activity", "")).strip() for item in bucket]
        merged["Activity"] = "; ".join(activity for activity in activities if activity)
        if any(_is_attack(item) for item in bucket):
            merged["Attack"] = True
        compacted.append(merged)
    return compacted


def scenario_of(name: str) -> str:
    """Map a company id or folder name onto a schedule-time profile."""
    text = (name or "").lower()
    if "finance" in text:
        return "finance"
    if "ai" in text:
        return "ai"
    return "internet"


def _clock_text(minute: int) -> str:
    return f"{minute // 60:02d}:{minute % 60:02d}"


def _unit(seed: str) -> float:
    digest = hashlib.sha256(seed.encode()).hexdigest()
    return int(digest[:8], 16) / 0x100000000


def _time_weight(scenario: str, minute: int) -> float:
    hour = minute / 60
    lunch = 12 <= hour < 14
    if scenario == "finance":
        if lunch:
            return 0.2
        if hour < 12.5:
            return 1.7
        if hour < 16.5:
            return 1.4
        if hour >= 17:
            return 0.25
        return 0.55
    if scenario == "ai":
        if hour < 11:
            return 0.35
        if lunch:
            return 0.3
        if hour >= 15:
            return 1.6
        return 0.75
    if lunch:
        return 0.3
    if hour >= 17.5:
        return 0.45
    return 1.0


def _pick_times(count: int, seed: str, scenario: str) -> list[str]:
    """Distinct clocks from 10:00 through 18:10, spread by at least 50 minutes."""
    if count < 1:
        return []
    candidates = list(range(10 * 60, 18 * 60 + 11, 10))
    ranked = []
    for minute in candidates:
        weight = _time_weight(scenario, minute)
        draw = _unit(f"{seed}:{minute}")
        score = draw ** (1 / weight) if weight else 0.0
        ranked.append((score, minute))
    ranked.sort(reverse=True)
    for gap in (50, 40, 30, 20):
        picked = []
        for _score, minute in ranked:
            if all(abs(minute - other) >= gap for other in picked):
                picked.append(minute)
            if len(picked) == count:
                break
        if len(picked) == count:
            return [_clock_text(minute) for minute in sorted(picked)]
    return [_clock_text(minute) for minute in sorted(minute for _score, minute in ranked[:count])]


def diversify_day_times(entries: list[dict[str, Any]], seed: str, scenario: str = "internet") -> list[dict[str, Any]]:
    """Replace collapsed clocks with a varied timetable. Activity text stays put."""
    rows = [entry for entry in entries if isinstance(entry, dict)]
    for entry, time in zip(rows, _pick_times(len(rows), seed, scenario_of(scenario))):
        entry["Time"] = time
    return entries


def enforce_daily_schedule_limit(
    schedule: Any,
    max_entries: int = 4,
) -> Any:
    """Apply the daily entry limit to either one day or a whole week."""

    if isinstance(schedule, dict):
        return {
            day: compact_schedule_entries(entries, max_entries)
            if isinstance(entries, list)
            else entries
            for day, entries in schedule.items()
        }
    if isinstance(schedule, list):
        return compact_schedule_entries(schedule, max_entries)
    return schedule
