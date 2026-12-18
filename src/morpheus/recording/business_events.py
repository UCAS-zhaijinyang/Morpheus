"""Optional independent review and duty-desk observations for native runs.

This file never reads employee activities, scenario placements or evaluation
labels. A journal is supplied before simulation. Missing records remain unknown.
"""

from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
import re

NAME = "business_events.jsonl"
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")
KINDS = {"review_opened", "review_signed", "duty_started", "duty_ended"}
TIME = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")
BASE = {"organization", "week", "date", "time", "department", "event"}


def _object(pairs):
    if len({k for k, _ in pairs}) != len(pairs):
        raise ValueError("duplicate business event field")
    return dict(pairs)


def parse(blob, calendar, organization):
    rows = []
    seen = set()
    for line in blob.decode("utf-8").splitlines():
        row = json.loads(line, object_pairs_hook=_object)
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("event"), str)
            or row["event"] not in KINDS
        ):
            raise ValueError("invalid business event")
        key = "card_id" if row["event"].startswith("review_") else "desk"
        if set(row) != BASE | {key}:
            raise ValueError("unexpected business event field")
        if (
            row["organization"] != organization
            or not isinstance(organization, str)
            or not organization
            or type(row["week"]) is not int
            or row["week"] <= 0
            or row["date"] not in WEEKDAYS
            or (row["week"], row["date"]) not in calendar
            or not isinstance(row["time"], str)
            or not TIME.fullmatch(row["time"])
            or not isinstance(row["department"], str)
            or not re.fullmatch(r"[\w .&()/+-]{1,100}", row["department"])
            or row["department"].strip().casefold()
            in {"", "unknown", "none", "departments"}
            or row["department"] != row["department"].strip()
            or row[key]
            not in (
                ("card-1", "card-2", "card-3")
                if key == "card_id"
                else ("tray-A", "tray-B")
            )
        ):
            raise ValueError("invalid business event scope or value")
        identity = (
            row["week"],
            row["date"],
            row["time"],
            row["department"],
            key,
            row[key],
        )
        if identity in seen:
            raise ValueError("conflicting or duplicate business events in one minute")
        seen.add(identity)
        rows.append(row)
    if not rows:
        raise ValueError("empty business event file")
    return rows


def snapshot(path, calendar, organization):
    if path is None:
        return None, None
    blob = Path(path).read_bytes()
    rows = parse(blob, set(calendar), organization)
    return blob, dict(
        schema="operations-v1", rows=len(rows), sha256=sha256(blob).hexdigest()
    )


def checked(root, manifest):
    spec = manifest.get("business_events")
    path = root / NAME
    if spec is None:
        if path.exists():
            raise ValueError("unexpected unbound business events")
        return []
    calendar = [(r["week"], r["date"]) for r in manifest["calendar"]]
    blob, observed = snapshot(path, calendar, manifest["organization_id"])
    if spec != observed:
        raise ValueError("changed independent business events")
    return parse(blob, set(calendar), manifest["organization_id"])


class BusinessEvents:
    """Show dated observations only within the known department and before the task."""

    def __init__(self, rows, roles, assignments):
        self.assignments = assignments
        self.rows = defaultdict(list)
        for row in rows:
            day = (row["week"] - 1) * 5 + WEEKDAYS.index(row["date"])
            self.rows[day, row["department"]].append(
                {
                    k: v
                    for k, v in row.items()
                    if k not in {"week", "date", "organization"}
                }
            )
        for group in self.rows.values():
            group.sort(key=lambda row: row["time"])
        self.departments = defaultdict(set)
        for role in roles:
            self.departments[role["abbr"]].add(role.get("department"))

    def attach(self, day):
        if not self.rows:
            return day
        roles = self.departments.get(day["user"].rsplit("-", 1)[0], set())
        if len(roles) != 1:
            return day
        department = next(iter(roles))
        agreed = self.assignments.get(day["user"], {}).get(str(day["day"]))
        if agreed != department:
            return day
        events = self.rows.get((day["day"], department), ())
        if not events:
            return day
        tasks = []
        for task in day["tasks"]:
            t = task["time"]
            if not isinstance(t, str) or not TIME.fullmatch(t):
                raise ValueError("invalid schedule time")
            before = [ev.copy() for ev in events if ev["time"] < t]
            tasks.append(dict(task, business_events=before) if before else task)
        return dict(day, tasks=tasks)
