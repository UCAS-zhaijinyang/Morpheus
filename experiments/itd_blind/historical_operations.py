"""Read archived operations without opening audit logs, labels or the native fixture."""

from __future__ import annotations

from collections import defaultdict, deque
import hashlib
from itertools import groupby
import json

from .operations_agent import OperationsInvestigation
from .operations_view import EditorIndex
from .peer_index import _edit_rows, _valid_time
from .public import ORGS, ROOT, WINDOW, date_for, file_hash

SCHEMA = "morpheus.historical-operations.v4"
DATA = ROOT / "output/morpheus/activity-actions-v3"
if (DATA / "operations_replay.json").is_file():
    DATA = DATA.parent / "backups/activity-actions-v3-historical-v4-20261218"
PUBLIC = "public-operations"
MISSING = ("open_resource", "consult_register", "publication_receipt")


class ArchiveIndex(EditorIndex):
    """Index the observed write clock, never the earlier start of the task."""

    def ingest(self, day):
        tasks = []
        for task in day["tasks"]:
            if "edit" not in task:
                continue
            edit = task["edit"]
            t = edit["written_at"]
            if (
                not _valid_time(t)
                or not _valid_time(task["time"])
                or t < task["time"]
                or len(edit["targets"]) != 1
                or len(task["editor_actions"]) != 1
                or task["editor_actions"][0]["operation"] != "submit_revision"
            ):
                raise ValueError("invalid historical write")
            tasks.append(dict(task, time=t))
        super().ingest(dict(day, tasks=tasks))
        for task in tasks:
            (row,) = _edit_rows(self.org, day, task)
            entry = self._history[row["object"]][-1]
            if entry["ref"] != row["ref"]:
                entry = next(
                    r
                    for r in reversed(self._history[row["object"]])
                    if r["ref"] == row["ref"]
                )
            entry["write_observation"] = {
                k: task["edit"][k]
                for k in ("write_path", "previous_value", "employee_department")
            }
            entry["write_observation"]["activity"] = task["activity"]


class ArchiveInvestigation(OperationsInvestigation):
    """Keep the native verifier strict. Unknown approvals cannot support a nomination."""

    def observations(self):
        data = super().observations()
        data["archive"] = {
            "not_recorded": list(MISSING),
            "department_register": "not_recorded",
            "edition_numbers": "historical; may be shared by multiple editors",
        }
        for alias, row in self.edits.items():
            data["editors"][alias]["write_observation"] = row["write_observation"]
        return data


def observations(org, release=DATA / PUBLIC):
    """Yield the same seven-workday interface as native data from detached files."""
    spec = json.loads((release / "release.json").read_text())
    if (
        org not in ORGS
        or spec.get("schema") != SCHEMA
        or set(spec["scenes"]) != set(ORGS)
        or spec.get("native") is not False
        or spec.get("fixture") is not False
    ):
        raise ValueError("expected archived employee observations")
    meta = spec["scenes"][org]
    source = release / f"{org}.jsonl"
    if (
        source.is_symlink()
        or meta["org"] != org
        or meta["backend"] != "archived_tinyagent"
        or meta["days"] != 5000
        or meta["employees"] != 100
        or file_hash(source) != meta["observations"]
    ):
        raise ValueError("archive integrity error")
    index = ArchiveIndex(org, meta["organization"])
    windows = defaultdict(lambda: deque(maxlen=WINDOW))
    roster = None
    seen = 0
    sha = hashlib.sha256()
    with source.open("rb") as stream:

        def records():
            for line in stream:
                sha.update(line)
                yield json.loads(line)

        for n, group in groupby(records(), lambda d: d["day"]):
            batch = list(group)
            people = {d["user"] for d in batch}
            if roster is None:
                roster = people
            if (
                n != seen
                or len(batch) != 100
                or len(people) != 100
                or roster != people
                or any(d["date"] != date_for(n) or not d["tasks"] for d in batch)
            ):
                raise ValueError("incomplete employee calendar")
            for day in batch:
                index.ingest(day)
            for day in batch:
                history = windows[day["user"]]
                history.append(day)
                yield list(history), index
            seen += 1
    if seen != 50 or sha.hexdigest() != meta["observations"]:
        raise ValueError("incomplete or modified archived release")
