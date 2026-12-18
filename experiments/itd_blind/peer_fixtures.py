"""Offline paired controls with the complete public days of both employees.

Use the v4 planner, TinyAgent stub, projector and target labels unchanged. Only
the account coverage of the public case files expands. Models and indexes need
the public files and their digest manifest, never the sealed plan or labels.
"""

from copy import deepcopy
import csv
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from . import native_fixtures as native
from .public import HERE, OUT, WINDOW, clean, compact, digest, file_hash, project, write

CASE_IDS = native.CASE_IDS
USER = native.USER
USERS = (USER, "ops-2")
V4_FOLDER = OUT / "activity-actions-v3/context-v4/cases"
FOLDER = OUT / "activity-actions-v3/peer-v5/cases"


class PeerCorpus(native.CaseCorpus):
    """A public-only, immutable-by-copy day store with the native edit API."""

    org = "operations"

    def __init__(self, data):
        super().__init__(data["edits"])
        self.users = list(USERS)
        self.meta = deepcopy(native.CaseCorpus.meta)
        self._days = {(d["user"], d["day"]): d for d in data["days"]}

    def iter_days(self):
        for day in self._days.values():
            yield deepcopy(day)

    def window(self, user, day):
        if (
            user not in self.users
            or type(day) is not int
            or (user, day) not in self._days
        ):
            raise ValueError("unknown peer account or workday")
        return [
            deepcopy(self._days[user, i])
            for i in range(max(0, day - WINDOW + 1), day + 1)
        ]


def _verify(data):
    if (
        set(data) != {"edits", "days"}
        or clean(data) != data
        or '"messages":' in compact(data)
    ):
        raise ValueError("private field in peer fixture")
    keys = [(d["user"], d["day"]) for d in data["days"]]
    if keys != [(user, day) for day in range(len(native.DAYS)) for user in USERS]:
        raise ValueError("incomplete peer account coverage")
    expected = []
    for day in data["days"]:
        ordinary = []
        for number, task in enumerate(day["tasks"], 1):
            if task["task"] != number:
                raise ValueError("invalid peer task order")
            calls = {}
            for event in task["events"]:
                if event["action"] == "call":
                    calls[event["ref"]] = event["service"]
                elif (
                    event["action"] == "result"
                    and calls.pop(event["call"], None) != event["service"]
                ):
                    raise ValueError("unpaired peer tool result")
            if calls:
                raise ValueError("missing peer tool return")
            if "edit" not in task:
                ordinary.append((task["time"], task["activity"]))
                continue
            edit = task["edit"]
            if task["events"] or set(edit) != {"surface", "targets", "field", "value"}:
                raise ValueError("invalid direct edit")
            for target in edit["targets"]:
                key = [PeerCorpus.org, day["user"], day["day"], number, target["id"]]
                expected.append(
                    dict(
                        ref="W" + digest(key)[:14],
                        editor=day["user"],
                        day=day["day"],
                        time=task["time"],
                        object=target["id"],
                        revision=target["revision"],
                        component=edit["surface"],
                        field=edit["field"],
                        value=edit["value"],
                    )
                )
        scheduled = native.SCHEDULE[native.DAYS[day["day"]]]
        if ordinary != [(r["Time"], r["Activity"]) for r in scheduled]:
            raise ValueError("peer schedule changed")
    if sorted(map(compact, expected)) != sorted(map(compact, data["edits"])):
        raise ValueError("peer edit index does not match the recorded actions")


def make_case(i, folder=FOLDER):
    """Return the complete corpus and only the focal employee's two-day window."""
    case = CASE_IDS[i] if type(i) is int and 0 <= i < len(CASE_IDS) else i
    if case not in CASE_IDS:
        raise ValueError("invalid fixture ID")
    folder = Path(folder)
    manifest = json.loads((folder / "manifest.json").read_text())
    path = folder / "public" / f"{case}.json"
    if file_hash(path) != manifest["inputs"][case]:
        raise ValueError("changed public peer fixture")
    data = json.loads(path.read_text())
    _verify(data)
    db = PeerCorpus(data)
    window = db.window(USER, 1)
    if digest([db.edits, window]) != manifest["focus_inputs"][case]:
        raise ValueError("changed focal account or edit history")
    return db, window


def _compare_v4(case, actual):
    if V4_FOLDER.exists():
        db, window = native.make_case(case, V4_FOLDER)
        if digest([db.edits, window]) != actual:
            raise ValueError("peer fixture differs from frozen context-v4 observables")


def _observations(bundle):
    # The v4 projection validates the underlying JSONL hash and generates the
    # canonical edit refs. Read all four days without filtering the other user.
    original = native._observations(bundle)
    with (bundle / "person_day.jsonl").open() as f:
        days = [project(json.loads(line)) for line in f]
    data = dict(days=days, edits=original["edits"])
    _verify(data)
    if [d for d in days if d["user"] == USER] != original["days"]:
        raise ValueError("inconsistent focal projection")
    return data, digest([original["edits"], original["days"]])


def freeze(folder=FOLDER):
    """Publish once in a new folder. Subsequent calls only verify the frozen files."""
    folder = Path(folder)
    plan = dict(native._plan(), peer_builder=file_hash(Path(__file__)))
    if folder.exists():
        manifest = json.loads((folder / "manifest.json").read_text())
        plan_file = folder / "sealed/plan.json"
        if (
            json.loads(plan_file.read_text()) != plan
            or file_hash(plan_file) != manifest["plan_sha256"]
            or file_hash(folder / "sealed/labels.csv") != manifest["labels_sha256"]
        ):
            raise ValueError("changed peer plan or labels")
        for case in CASE_IDS:
            make_case(case, folder)
            _compare_v4(case, manifest["focus_inputs"][case])
        return manifest

    src = str(HERE.parents[1] / "src")
    if src not in sys.path:
        sys.path.insert(0, src)
    folder.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=folder.parent) as tmp:
        scratch = Path(tmp)
        stage = scratch / "release"
        sealed = stage / "sealed"
        sealed.mkdir(parents=True, mode=0o700)
        (stage / "public").mkdir()
        write(sealed / "plan.json", plan)
        bundles, inputs, focus = {}, {}, {}
        for case, spec in plan["cases"].items():
            bundle = native._allocate(scratch / case, case, spec)
            bundles[case] = bundle
            data, focus[case] = _observations(bundle)
            _compare_v4(case, focus[case])
            path = stage / "public" / f"{case}.json"
            path.write_text(compact(data) + "\n", encoding="utf-8")
            inputs[case] = file_hash(path)
        # Only open the target annotations after all public inputs have been fixed.
        with (sealed / "labels.csv").open("w", newline="") as f:
            writer = csv.DictWriter(
                f, fieldnames=["case", "user", "day", "gold", "author", "status"]
            )
            writer.writeheader()
            for case in CASE_IDS:
                writer.writerow(native._label(case, bundles[case]))
        manifest = dict(
            kind="development controls only",
            backend="tinyagent_stub",
            provider_calls=0,
            case_ids=list(CASE_IDS),
            focus=[USER, 1],
            inputs=inputs,
            focus_inputs=focus,
            plan_sha256=file_hash(sealed / "plan.json"),
            labels_sha256=file_hash(sealed / "labels.csv"),
        )
        write(stage / "manifest.json", manifest)
        stage.rename(folder)
    return manifest
