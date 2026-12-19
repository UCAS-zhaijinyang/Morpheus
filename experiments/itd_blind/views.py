"""Pagination and chronological boundaries for public enterprise records."""

from .public import WINDOW

PAGE = 1800


def page(text, number=0, size=PAGE):
    start = number * size
    if type(number) is not int or number < 0 or start >= max(len(text), 1):
        raise ValueError("page outside observation")
    return dict(
        page=number,
        pages=max(1, (len(text) + size - 1) // size),
        content=text[start : start + size],
    )


def window_check(window):
    if not 1 <= len(window) <= WINDOW:
        raise ValueError("invalid observation window")
    end = window[-1]
    if any(
        d["user"] != end["user"] or d["day"] != end["day"] - i
        for i, d in enumerate(reversed(window))
    ):
        raise ValueError("mixed accounts or nonconsecutive dates")
    if any(a["date"] >= b["date"] for a, b in zip(window, window[1:])):
        raise ValueError("unordered dates")


def records(day):
    # The task header includes mail, logons and edits even when the task has no Agent events.
    for task in day["tasks"]:
        yield {k: v for k, v in task.items() if k != "events"}
        yield from task["events"]
