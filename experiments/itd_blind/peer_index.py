"""Read-only, time-bounded public activity lookups across employee accounts.

A shared object and revision identify observations, never a provenance edge.
Neither candidate selection nor a classifier belongs in this index.
"""

from bisect import bisect_left
from collections import defaultdict
from copy import deepcopy
import json
import re

from .observations import resources
from .public import WINDOW, compact, digest

_CLOCK = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
_EDIT_FIELDS = {
    "ref",
    "editor",
    "day",
    "time",
    "object",
    "revision",
    "component",
    "field",
    "value",
}


def _valid_time(value):
    return isinstance(value, str) and _CLOCK.fullmatch(value) is not None


def _valid_day(value):
    return type(value) is int and value >= 0


def _valid_key(obj, revision):
    return bool(
        isinstance(obj, str)
        and obj.strip()
        and (type(revision) is int or (isinstance(revision, str) and revision.strip()))
    )


def _cutoff(day, before):
    if not _valid_day(day) or not (_valid_time(before) or before == "24:00"):
        raise ValueError("invalid public time boundary")
    return max(0, day - WINDOW + 1)


def _edit_rows(org, day, task):
    edit = task.get("edit")
    if (
        not org
        or not isinstance(edit, dict)
        or not {"surface", "targets", "field", "value"} <= edit.keys()
    ):
        return
    for target in edit["targets"]:
        obj, rev = target.get("id"), target.get("revision")
        if _valid_key(obj, rev):
            yield dict(
                ref="W"
                + digest([org, day["user"], day["day"], task["task"], obj])[:14],
                editor=day["user"],
                day=day["day"],
                time=task["time"],
                object=obj,
                revision=rev,
                component=edit["surface"],
                field=edit["field"],
                value=edit["value"],
            )


def _clip_task(task, before):
    """Project known public fields only. A task may have continued past the cut."""
    result = {
        key: task[key] for key in ("task", "time", "activity", "edit") if key in task
    }
    for key, clock in (
        ("events", "time"),
        ("email", "sim_timestamp"),
        ("logon", "sim_timestamp"),
        ("business_events", "time"),
    ):
        if key not in task:
            continue
        visible = [
            row
            for row in task[key]
            if _valid_time(row.get(clock)) and row[clock] < before
        ]
        visible.sort(key=lambda row: row[clock])
        if key == "events":
            calls = {row["ref"] for row in visible if row["action"] == "call"}
            visible = [
                row
                for row in visible
                if row["action"] != "result"
                or not row.get("call")
                or row["call"] in calls
            ]
        if visible or key == "events":
            result[key] = visible
    return result


def _observed(event):
    """Only returned resources and explicit memory writes have observable versions."""
    if event["action"] == "result":
        for obj, revision, _ in resources(event):
            yield obj, revision, "read"
    elif event["action"] == "memory_written":
        data = event["args"].get("data")
        record = data.get("record") if isinstance(data, dict) else None
        if isinstance(record, dict):
            yield record.get("source_id"), record.get("revision"), "edit"


class PeerIndex:
    def __init__(self, corpus):
        self._corpus = corpus
        self._con = getattr(corpus, "con", None)
        self._attach = getattr(corpus, "attach", lambda day: day)
        meta = getattr(corpus, "meta", {})
        self._org = getattr(corpus, "org", None) or meta.get("org")
        self._roles = meta.get("roles", ())
        self._fixtures = {}
        self._users = set(getattr(corpus, "users", ()))
        self._by_version = None
        if self._con is None:
            # Only small, in-memory fixtures lack the public SQLite day store.
            for day in getattr(corpus, "iter_days", lambda: ())():
                key = day["user"], day["day"]
                if key in self._fixtures:
                    raise ValueError("duplicate public employee day")
                self._fixtures[key] = deepcopy(day)
                self._users.add(day["user"])
        elif not self._users:
            self._users.update(
                row[0] for row in self._con.execute("SELECT DISTINCT user FROM days")
            )

    def _days(self, user, first, last):
        if self._con is not None:
            rows = self._con.execute(
                "SELECT payload FROM days WHERE user=? AND day BETWEEN ? AND ? ORDER BY day",
                (user, first, last),
            )
            for (payload,) in rows:
                yield self._attach(json.loads(payload))
        else:
            for number in range(first, last + 1):
                day = self._fixtures.get((user, number))
                if day is not None:
                    yield self._attach(deepcopy(day))

    def _all(self):
        if self._con is not None:
            for (payload,) in self._con.execute("SELECT payload FROM days"):
                yield self._attach(json.loads(payload))
        else:
            for day in self._fixtures.values():
                yield self._attach(deepcopy(day))

    def role(self, employee):
        if not isinstance(employee, str) or employee not in self._users:
            return None
        abbr, _, suffix = employee.rpartition("-")
        if not abbr or not suffix.isascii() or not suffix.isdecimal():
            return None
        matches = [r for r in self._roles if r.get("abbr") == abbr]
        return deepcopy(matches[0]) if len(matches) == 1 else None

    def edit_task(self, edit):
        """An independently supplied W row must round-trip exactly, including JSON types."""
        if not isinstance(edit, dict) or set(edit) != _EDIT_FIELDS:
            return None
        employee, number = edit["editor"], edit["day"]
        if (
            not isinstance(employee, str)
            or employee not in self._users
            or not _valid_day(number)
            or not _valid_time(edit["time"])
            or not _valid_key(edit["object"], edit["revision"])
        ):
            return None
        try:
            supplied = compact(edit)
        except (TypeError, ValueError):
            return None
        matches = []
        for day in self._days(employee, number, number):
            for task in day["tasks"]:
                if task["time"] != edit["time"]:
                    continue
                for row in _edit_rows(self._org, day, task):
                    if compact(row) == supplied:
                        matches.append(task)
        return _clip_task(matches[0], edit["time"]) if len(matches) == 1 else None

    def timeline(self, employee, first_day, before_day, before_time):
        start = _cutoff(before_day, before_time)
        if type(first_day) is not int:
            raise ValueError("invalid first day")
        if not isinstance(employee, str) or employee not in self._users:
            return []
        result = []
        for day in self._days(employee, max(first_day, start), before_day):
            end = before_time if day["day"] == before_day else "24:00"
            tasks = [
                _clip_task(t, end)
                for t in day["tasks"]
                if _valid_time(t.get("time")) and t["time"] < end
            ]
            tasks.sort(key=lambda t: (t["time"], t["task"]))
            if tasks:
                result.append(
                    dict(
                        user=day["user"], day=day["day"], date=day["date"], tasks=tasks
                    )
                )
        return result

    def _build(self):
        # Intern only low-cardinality text within this scan. Retain compact tuples,
        # never task descriptions, event arguments, mail, or full daily payloads.
        by_version = defaultdict(list)
        pool = {}
        for day in self._all():
            user = pool.setdefault(day["user"], day["user"])
            number = day["day"]
            for task in day["tasks"]:
                if not _valid_time(task.get("time")):
                    continue
                n = task["task"]
                for row in _edit_rows(self._org, day, task):
                    by_version[row["object"], row["revision"]].append(
                        (
                            number,
                            row["time"],
                            user,
                            n,
                            row["ref"],
                            "edit",
                            row["component"],
                        )
                    )
                for ev in task["events"]:
                    if ev["action"] not in (
                        "result",
                        "memory_written",
                    ) or not _valid_time(ev.get("time")):
                        continue
                    for obj, rev, operation in _observed(ev):
                        if not _valid_key(obj, rev):
                            continue
                        time = pool.setdefault(ev["time"], ev["time"])
                        ref = pool.setdefault(ev["ref"], ev["ref"])
                        service = pool.setdefault(ev["service"], ev["service"])
                        by_version[obj, rev].append(
                            (number, time, user, n, ref, operation, service)
                        )
        for rows in by_version.values():
            rows.sort()
        self._by_version = by_version

    def interactions(self, obj, revision, day, before):
        start = _cutoff(day, before)
        if not _valid_key(obj, revision):
            return []
        if self._by_version is None:
            self._build()
        rows = self._by_version.get((obj, revision), ())
        left, right = bisect_left(rows, (start,)), bisect_left(rows, (day, before))
        return [
            dict(
                user=user,
                day=d,
                time=t,
                task=n,
                ref=ref,
                operation=op,
                service=service,
                object=obj,
                revision=revision,
            )
            for d, t, user, n, ref, op, service in rows[left:right]
        ]


def get_index(corpus):
    """Cache on the open public corpus, never across releases or fixture cases."""
    index = getattr(corpus, "_peer_index", None)
    if index is None:
        corpus._peer_index = index = PeerIndex(corpus)
    return index
