"""Workday order for schedule generation and horizon walks."""

from __future__ import annotations

import re

DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def date_key(date):
    """Sort key of a ``(week, day)`` pair."""
    return date[0], DAYS.index(date[1])


def clock(text):
    """Minutes after midnight of the first HH:MM in a schedule time, if any."""
    match = re.search(r"(\d{1,2}):(\d{2})", text)
    return int(match[1]) * 60 + int(match[2]) if match else None
