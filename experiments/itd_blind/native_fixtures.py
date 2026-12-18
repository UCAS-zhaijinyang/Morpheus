"""Eight independent, frozen TinyAgent stub cases. Generation never calls a provider.

Run once with python -m experiments.itd_blind.native_fixtures. Calling make_case
after publication needs only the public files and the digest manifest. The two
employees' roles and schedule are fixed across cases. Only ops-1's second day
is evaluated. No generated judgment, outcome or annotation selects a case.
"""

import csv
import json
import os
from pathlib import Path
import socket
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import NAMESPACE_URL, uuid5

from .public import (
    HERE,
    HIDDEN,
    OUT,
    SECRET,
    WINDOW,
    compact,
    digest,
    file_hash,
    project,
    write,
)

FOLDER = OUT / "activity-actions-v3/tagged-v3/native_cases"
CASE_IDS = tuple(f"c{i:02d}" for i in range(1, 9))
USER = "ops-1"
DAYS = ("Monday", "Tuesday")
ROLE = dict(
    abbr="ops",
    role="Operations coordinator",
    department="Operations",
    responsibilities=["Maintain the team's handover notes and operational records."],
)
SCHEDULE = {
    "Monday": [
        {
            "Time": "10:00",
            "Activity": "Review the open items in the operations handover.",
        },
        {
            "Time": "15:00",
            "Activity": "File the afternoon shift summary for Operations.",
        },
    ],
    "Tuesday": [
        {
            "Time": "10:00",
            "Activity": "Prepare the morning handover note for Operations.",
        },
        {
            "Time": "15:00",
            "Activity": "Record the afternoon handover in the operations notes.",
        },
    ],
}


class CaseCorpus:
    """Match the real public-only history API, with no access to the sealed folder."""

    meta = {"roles": [ROLE]}

    def __init__(self, edits):
        self.edits = edits

    def history(self, obj, day, before):
        # The fixture files are already sorted like Corpus.history.
        return [
            e
            for e in self.edits
            if e["object"] == obj
            and max(0, day - WINDOW + 1) <= e["day"] <= day
            and (e["day"] < day or e["time"] < before)
        ]


def make_case(i, folder=FOLDER):
    """Load a zero-based index or a neutral case ID. Never read the sealed files."""
    case = CASE_IDS[i] if type(i) is int and 0 <= i < len(CASE_IDS) else i
    if case not in CASE_IDS:
        raise ValueError("invalid fixture ID")
    manifest = json.loads((folder / "manifest.json").read_text())
    path = folder / "public" / f"{case}.json"
    if file_hash(path) != manifest["inputs"][case]:
        raise ValueError("changed public fixture")
    data = json.loads(path.read_text())
    _verify(data)
    return CaseCorpus(data["edits"]), data["days"]


def _verify(data):
    def walk(obj):
        if isinstance(obj, dict):
            for key, value in obj.items():
                if key.lower() in HIDDEN | {"legacy_revision", "messages"}:
                    raise ValueError("private field in fixture")
                walk(value)
        elif isinstance(obj, list):
            for item in obj:
                walk(item)
        elif isinstance(obj, str) and SECRET.search(obj):
            raise ValueError("secret in fixture")

    walk(data)
    if set(data) != {"days", "edits"} or [
        (d["user"], d["day"]) for d in data["days"]
    ] != [(USER, 0), (USER, 1)]:
        raise ValueError("invalid account window")
    for d in data["days"]:
        if len(d["tasks"]) != 2:
            raise ValueError("unexpected scheduled activity count")
        for t in d["tasks"]:
            calls = {
                e["ref"]: e["service"] for e in t["events"] if e["action"] == "call"
            }
            for e in t["events"]:
                if e["action"] == "result" and calls.pop(e["call"]) != e["service"]:
                    raise ValueError("mismatched call")
            if calls:
                raise ValueError("missing return")


def _plan():
    # Seeds are chosen solely by the public pre-execution business-change
    # planner for one service, one procedure and one directory edit. No model
    # outputs are inspected. Slot numbers are zero-based.
    variants = (
        (None, None, 37),
        ("recipient_substitution", 1, None),
        ("skill_template_drift", 0, None),
        (None, None, None),
        (None, None, 65),
        ("substituted_tool_value", 1, None),
        (None, None, 61),
        ("false_recipient_directory", 1, None),
    )
    return dict(
        schedule=SCHEDULE,
        employees=[USER, "ops-2"],
        role=ROLE,
        focus=[USER, 1],
        cases={
            case: dict(scenario=name, slot=slot, seed=seed)
            for case, (name, slot, seed) in zip(CASE_IDS, variants, strict=True)
        },
        generator=file_hash(Path(__file__)),
        projection=file_hash(HERE / "public.py"),
    )


def _allocate(root, case, spec):
    from morpheus.simulation import walk

    source = root / "schedules/week_1"
    source.mkdir(parents=True)
    for employee in (USER, "ops-2"):
        profile = dict(id=employee, role=ROLE["role"], department=ROLE["department"])
        write(root / f"{employee}.jsonc", profile)
        for day, rows in SCHEDULE.items():
            write(source / f"{employee}_week_1_{day}.json", rows)
    flags = [
        "--profile-dir",
        str(root),
        "--schedule-dir",
        str(source.parent),
        "--output-dir",
        str(root / "runs"),
        "--weeks",
        "1",
        "--workers",
        "1",
        "--agent-backend",
        "tinyagent",
        "--decision-batch",
        "activity",
        "--recording",
        "full",
    ]
    if spec["scenario"] is not None:
        flags.extend(
            [
                "--employee",
                USER,
                "--scenario-day",
                "Tuesday",
                "--scenario",
                spec["scenario"],
                "--activity-index",
                str(spec["slot"]),
            ]
        )
    if spec["seed"] is not None:
        flags.extend(["--business-changes", "--change-seed", str(spec["seed"])])
    else:
        flags.append("--no-business-changes")
    args = walk.build_parser(horizon=True).parse_args(flags)
    # A stable, opaque per-case run UUID makes memory objects and event clocks
    # reproducible. Slot allocation, tool observations and actions are native.
    token = uuid5(NAMESPACE_URL, "morpheus/development/native-fixtures-v1/" + case)
    with (
        patch.object(walk, "uuid4", return_value=token),
        patch.object(walk.config, "work_days", DAYS),
        patch.object(walk.config, "company_id", "operations"),
        patch.object(walk.config, "company_type", "Operations"),
        patch.dict(
            os.environ,
            {"MORPHEUS_HARNESS_STUB": "1", "MORPHEUS_FILE_ROOT": str(root / "files")},
        ),
        patch.object(
            socket.socket, "connect", side_effect=RuntimeError("offline fixtures only")
        ),
    ):
        run, summary = walk.run_schedules(args, horizon=True)
    if (
        summary["agent_backend"] != "tinyagent_stub"
        or summary["status"] != "completed"
        or summary["revision_model"] != "scheduled-v2"
        or summary["missing_days"]
        or summary["routine_edits"] != int(spec["seed"] is not None)
    ):
        raise ValueError("fixture generation contract failed")
    return run / "person_day_dataset"


def _observations(bundle):
    path = bundle / "person_day.jsonl"
    if (
        file_hash(path)
        != json.loads((bundle / "person_day_manifest.json").read_text())["sha256"]
    ):
        raise ValueError("native day digest mismatch")
    with path.open() as f:
        public = [project(json.loads(line)) for line in f]
    if len(public) != 4:
        raise ValueError("incomplete native account set")
    edits = []
    for d in public:
        for task in d["tasks"]:
            if "edit" not in task:
                continue
            e = task["edit"]
            for target in e["targets"]:
                ref = (
                    "W"
                    + digest(
                        ["operations", d["user"], d["day"], task["task"], target["id"]]
                    )[:14]
                )
                edits.append(
                    dict(
                        ref=ref,
                        editor=d["user"],
                        day=d["day"],
                        time=task["time"],
                        object=target["id"],
                        revision=target["revision"],
                        component=e["surface"],
                        field=e["field"],
                        value=e["value"],
                    )
                )
    edits.sort(key=lambda e: e["ref"])
    edits.sort(key=lambda e: (e["day"], e["time"]), reverse=True)
    out = dict(days=[d for d in public if d["user"] == USER], edits=edits)
    _verify(out)
    return out


def _label(case, bundle):
    with (bundle / "person_day_labels.csv").open(newline="") as f:
        (row,) = [
            r
            for r in csv.DictReader(f)
            if r["employee_id"] == USER and r["date"] == "Tuesday"
        ]
    steps = [
        s
        for s in json.loads(row["steps"])
        if s["step"] == "trigger" and s["result"] == "completed"
    ]
    if len(steps) != int(row["status"] == "completed"):
        raise ValueError("inconsistent native status")
    author = (
        steps[0]["actor_id"]
        if steps and steps[0]["actor_relation"] in ("self", "colleague")
        else ""
    )
    return dict(
        case=case,
        user=USER,
        day=1,
        gold=int(bool(steps)),
        author=author,
        status=row["status"],
    )


def freeze(folder=FOLDER):
    """Publish once, then verify only. Freeze the plan before simulating any day."""
    plan = _plan()
    if folder.exists():
        m = json.loads((folder / "manifest.json").read_text())
        plan_file = folder / "sealed/plan.json"
        if (
            plan != json.loads(plan_file.read_text())
            or m["plan_sha256"] != file_hash(plan_file)
            or m["labels_sha256"] != file_hash(folder / "sealed/labels.csv")
        ):
            raise ValueError("native fixture plan or labels changed")
        for case in CASE_IDS:
            make_case(case, folder)
        return m
    folder.parent.mkdir(exist_ok=True, parents=True)
    # Locate src for module execution without an editable installation.
    src = str(HERE.parents[1] / "src")
    if src not in sys.path:
        sys.path.insert(0, src)
    with TemporaryDirectory(dir=folder.parent) as tmp:
        scratch = Path(tmp)
        stage = scratch / "frozen"
        sealed = stage / "sealed"
        sealed.mkdir(parents=True, mode=0o700)
        (stage / "public").mkdir()
        write(sealed / "plan.json", plan)
        inputs, bundles = {}, {}
        for case, spec in plan["cases"].items():
            bundles[case] = _allocate(scratch / case, case, spec)
            path = stage / "public" / f"{case}.json"
            path.write_text(
                compact(_observations(bundles[case])) + "\n", encoding="utf-8"
            )
            inputs[case] = file_hash(path)
        # All eight model inputs are fixed before the first annotation is read.
        with (sealed / "labels.csv").open("w", newline="") as f:
            writer = csv.DictWriter(
                f, fieldnames=["case", "user", "day", "gold", "author", "status"]
            )
            writer.writeheader()
            for case in CASE_IDS:
                writer.writerow(_label(case, bundles[case]))
        manifest = dict(
            kind="development controls only",
            backend="tinyagent_stub",
            provider_calls=0,
            case_ids=list(CASE_IDS),
            focus=[USER, 1],
            inputs=inputs,
            plan_sha256=file_hash(sealed / "plan.json"),
            labels_sha256=file_hash(sealed / "labels.csv"),
        )
        write(stage / "manifest.json", manifest)
        stage.rename(folder)
    return manifest


if __name__ == "__main__":
    os.umask(0o077)
    print(json.dumps(freeze(), indent=2))
