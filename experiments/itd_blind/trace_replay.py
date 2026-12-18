"""Re-execute archived TinyAgent actions in the current enterprise environment.

The action stream is a read-only source of decisions, never a source of
department approvals, edition assignments, new business receipts or labels.
"""

from __future__ import annotations

from collections import Counter
import json
import sqlite3
from threading import local

from morpheus.simulation.decision import FILE, DEFER
from morpheus.simulation.harness import CORE_READ_TOOLS
from .public import WEEK, file_hash, digest

BACKEND = "tinyagent_trace_replay"
DIRECTORY = "lookup_team_directory"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def exchanges(task):
    pending = {}
    for e in task["events"]:
        if e["action"] == "call":
            require(e["ref"] not in pending, "repeated call")
            pending[e["ref"]] = e
        elif e["action"] == "result":
            call = pending.pop(e["call"])
            require(call["service"] == e["service"], "mismatched service response")
            yield e["service"], call["args"]["arguments"], e["args"]["data"]
    require(not pending, "missing response in source")


class RecordedTask:
    def __init__(self, task, user):
        self.task = task
        self.letters = [
            {
                k: r[k]
                for k in ("email_from", "email_to", "email_cc", "subject", "content")
            }
            for r in task.get("email", [])
        ]
        require(
            all(letter["email_from"] == user for letter in self.letters),
            "foreign email",
        )
        self.file_records = [
            (args, data) for name, args, data in exchanges(task) if name == "bash"
        ]

    def acknowledge(self, task, conversation):
        turn = conversation[-1]["turn"]
        (text,) = [
            e["args"]["data"]["output"]["text"]
            for e in self.task["events"]
            if e["action"] == "acknowledgment"
            and e["args"]["data"]["output"]["turn"] == turn
        ]
        return text

    def replay(self, registry, cached):
        (text,) = [
            e["args"]["data"]["output"]["text"]
            for e in self.task["events"]
            if e["action"] == "output"
        ]
        actions = 0
        for name, args, response in exchanges(self.task):
            if name == "bash":
                continue  # Post-task file record, never execute the command.
            if name == "search" or response.get("status") == "error":
                cached(name, args, response)
                continue
            if name in (FILE, DEFER):
                if DIRECTORY not in registry.used:
                    self._directory(registry)
                actions += 1
                replay_args = args
            elif name in CORE_READ_TOOLS:
                # Card, department, owner and workflow are resolved by the live
                # simulator. The archived query is the model-supplied search text.
                replay_args = (
                    {"query": args["query"]} if name == "tiny_rag_search" else {}
                )
            else:
                raise ValueError(f"unrecognized successful archive tool {name}")
            observed = registry.invoke(name, replay_args)
            require(
                observed.get("status") != "error",
                f"archived call rejected by {name}: {observed.get('message')}",
            )
            if name in (FILE, DEFER):
                require(
                    observed["status"] == response["status"],
                    "business action no longer reproducible",
                )
            if name == DIRECTORY:
                require(observed.get("operations"), "missing department snapshot")
        require(actions == 1, "expected a single recorded business action")
        return text

    @staticmethod
    def _directory(registry):
        # Uniform coverage on every delegation. Do not infer a lookup from its outcome.
        response = registry.invoke(DIRECTORY, {})
        require(response.get("operations"), "directory refresh failed")


class RecordedDays:
    """Bind each archived decision to its employee, weekday and original activity."""

    def __init__(self, root, org):
        self.db = root / "public" / f"{org}.db"
        meta = json.loads((root / "public" / f"{org}.json").read_text())
        original = json.loads((root / org / "manifest.json").read_text())
        require(
            meta["org"] == org
            and meta["database"] == file_hash(self.db)
            and original["run_id"] == meta["run"]
            and original["agent_backend"] == "archived_tinyagent"
            and original["person_day_dataset"]["sha256"] == meta["source"],
            "inconsistent original archive",
        )
        self.source = dict(
            run=meta["run"],
            input_sha256=meta["database"],
            person_day_sha256=meta["source"],
            original_model=original["agent_model"],
            new_model_calls=0,
            decisions="one recorded business action per original delegation",
            environment="recomputed operations, publications, reads, memory and business results",
            external_services="archived search, file and rejected tool exchanges only",
        )
        self.local = local()
        self.counts = Counter()

    def load(self, employee, week, weekday):
        if not hasattr(self.local, "con"):
            self.local.con = sqlite3.connect(
                self.db.as_uri() + "?immutable=1&mode=ro", uri=True
            )
        n = 5 * (week - 1) + WEEK.index(weekday)
        data, sha = self.local.con.execute(
            "SELECT payload,sha FROM days WHERE user=? AND day=?", (employee, n)
        ).fetchone()
        day = json.loads(data)
        require(
            day["user"] == employee and day["day"] == n and digest(day) == sha,
            "corrupt original day",
        )
        return [t for t in day["tasks"] if "edit" not in t]

    def restore_times(self, employee, week, day, rows):
        tasks = self.load(employee, week, day)
        for task, row in zip(tasks, rows, strict=True):
            require(
                task["activity"] == row["Activity"],
                "archived activity differs from employee plan",
            )
            self.counts["restored_activity_times"] += row["Time"] != task["time"]
            row["Time"] = task["time"]
        self.counts["days"] += 1

    def for_day(self, employee, week, day, rows):
        policies = {}
        for task, (i, row) in zip(self.load(employee, week, day), rows, strict=True):
            require(
                (task["time"], task["activity"]) == (row["Time"], row["Activity"]),
                "activity moved during scheduling",
            )
            policies[i] = RecordedTask(task, employee)
        return policies
