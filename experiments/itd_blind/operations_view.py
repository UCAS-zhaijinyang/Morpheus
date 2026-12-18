"""Public employee-console observations for native runs. No label or join table."""

from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
import re

from morpheus.simulation.operations import event_ref

from .peer_index import _edit_rows, _valid_time
from .public import WINDOW, WEEK, clean, project


def _only(record, fields):
    if not isinstance(record, dict) or set(record) - set(fields.split()):
        raise ValueError("unknown field in public editor evidence")
    return record


_ALLOWED_FACTS = "value record_ids recipient disposition available"
_ACTIONS = (
    "open_resource",
    "consult_register",
    "submit_revision",
    "publication_receipt",
)


def report_view(value):
    if value is None:
        return None
    _only(value, "organization department card_id entries")
    for item in value["entries"]:
        _only(item, "ref week date time event desk member series")
        if item.get("ref") != event_ref(
            {**{k: value[k] for k in ("organization", "department", "card_id")}, **item}
        ):
            raise ValueError("business event citation mismatch")
    return clean(value)


def _console(actions):
    if not isinstance(actions, list) or not actions or len(actions) % 4:
        raise ValueError("incomplete public console session")
    for i, row in enumerate(actions):
        _only(row, "sequence operation data")
        if (
            type(row["sequence"]) is not int
            or row["sequence"] != i + 1
            or row["operation"] != _ACTIONS[i % 4]
        ):
            raise ValueError("out-of-order console operation")
        data = row["data"]
        if i % 4 == 0:
            _only(data, "id revision facts scope status")
            _only(data.get("facts", {}), _ALLOWED_FACTS)
            _only(data.get("scope", {}), "card_id owner workflow")
        elif i % 4 == 1:
            _only(data, "report briefing")
            report_view(data["report"])
            if data.get("briefing") is not None:
                _only(data["briefing"], "as_of report")
                report_view(data["briefing"]["report"])
        elif i % 4 == 2:
            _only(data, "id section field value workflow")
            if isinstance(data["value"], dict) or (
                isinstance(data["value"], list)
                and not all(isinstance(v, str) for v in data["value"])
            ):
                raise ValueError("invalid submitted value")
        else:
            _only(data, "id revision status")
    return clean(actions)


def public_day(raw):
    """Extend the frozen projector without changing the behavior-v6 corpus."""
    day = project(raw)
    for task, activity in zip(day["tasks"], raw["activities"], strict=True):
        obs = activity["observations"]
        if "editor_actions" in obs:
            if "edit" not in task:
                raise ValueError("editor session has no employee edit")
            task["editor_actions"] = _console(obs["editor_actions"])
        for e in task["events"]:
            if e["action"] == "result" and e["service"] == "lookup_team_directory":
                report_view(e["args"]["data"].get("operations"))
    return day


def event_date(week, date):
    if type(week) is not int or week < 1 or date not in WEEK:
        raise ValueError("invalid working date")
    return 5 * (week - 1) + WEEK.index(date)


def valid_report(report, day, before, org, department, card):
    """Reject missing scopes, duplicates, future facts, and ambiguous clocks."""
    if (
        not isinstance(report, dict)
        or not department
        or not card
        or not org
        or report.get("organization") != org
        or report.get("department") != department
        or report.get("card_id") != card
        or not _valid_time(before)
    ):
        return False
    try:
        report_view(report)
        for row in report["entries"]:
            if not _valid_time(row["time"]) or (
                event_date(row["week"], row["date"]),
                row["time"],
            ) >= (day, before):
                return False
    except (KeyError, TypeError, ValueError):
        return False
    return True


class EditorIndex:
    """Public edit histories, bounded to this organization and the preceding seven working days."""

    def __init__(self, org, company):
        self.org, self.company = org, company
        self._history = defaultdict(list)
        self._versions = defaultdict(list)
        self._last = -1
        self._seen = set()

    def ingest(self, day):
        n = day["day"]
        if n < self._last or (day["user"], n) in self._seen:
            raise ValueError("out of order or duplicate day")
        self._last = n
        self._seen.add((day["user"], n))
        for task in day["tasks"]:
            actions = task.get("editor_actions", [])
            for i, row in enumerate(_edit_rows(self.org, day, task)):
                if not _valid_time(task["time"]):
                    raise ValueError("invalid edit time")
                entry = dict(
                    **row,
                    task=task["task"],
                    actions=deepcopy(actions[i * 4 : i * 4 + 4]),
                )
                self._history[row["object"]].append(entry)
                if type(row["revision"]) is int:
                    self._versions[row["object"], row["revision"]].append(entry)

    def history(self, obj, day, before, user=None, task=None, *, revision=None):
        if (
            not _valid_time(before)
            or not isinstance(obj, str)
            or not re.search(r"\S", obj)
        ):
            return []
        lower = max(0, day - WINDOW + 1)
        history = (
            self._history.get(obj, ())
            if revision is None
            else self._versions.get((obj, revision), ())
        )
        return [
            deepcopy(row)
            for row in history
            if lower <= row["day"]
            and (
                (row["day"], row["time"]) < (day, before)
                or (
                    (row["day"], row["time"]) == (day, before)
                    and row["editor"] == user
                    and type(task) is int
                    and row["task"] < task
                )
            )
        ]

    def edition(self, obj, revision, day, before, user, task):
        if type(revision) is not int or revision <= 0:
            return []
        return self.history(obj, day, before, user, task, revision=revision)
