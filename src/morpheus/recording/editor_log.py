"""Check the independent employee-console export at the CSV ingestion boundary."""

from __future__ import annotations

from collections import defaultdict
import json

from morpheus.simulation.operations import Journal, NAME, check_journal


TABLE = "editor_actions.csv"
OPS = ("open_resource", "consult_register", "submit_revision", "publication_receipt")


def file_digest(path):
    with path.open("rb") as f:
        import hashlib

        return hashlib.file_digest(f, "sha256").hexdigest()


def _validate(actions, edit, activity, journal):
    if len(actions) != 4 * len(edit["targets"]):
        raise ValueError("missing or extra editor action")
    for n, action in enumerate(actions):
        if action["sequence"] != n + 1 or action["operation"] != OPS[n % 4]:
            raise ValueError("editor action order differs from console session")
    for i, target in enumerate(edit["targets"]):
        opened, consulted, submitted, receipt = (
            a["data"] for a in actions[i * 4 : i * 4 + 4]
        )
        if (
            receipt != dict(**target, status="published")
            or type(receipt.get("revision")) is not int
        ):
            raise ValueError(
                "editor publication receipt differs from the issued edition"
            )
        if opened.get("id") != target["id"] or opened.get("status") not in (
            "opened",
            "new",
            "unavailable",
        ):
            raise ValueError("editor opened a different object")
        if opened["status"] == "opened" and (
            type(opened["revision"]) is not int
            or not 0 < opened["revision"] < target["revision"]
        ):
            raise ValueError("invalid editor base revision")
        if opened["status"] == "new" and (
            opened["revision"] is not None or opened["facts"]
        ):
            raise ValueError("invalid initial editor resource")
        if (
            submitted.get("id") != target["id"]
            or submitted.get("field") != edit["field"]
            or type(submitted.get("value")) is not type(edit["value"])
            or submitted["value"] != edit["value"]
            or submitted.get("section") not in ("facts", "filing_rule")
            or (
                submitted["section"] == "filing_rule"
                and (edit["surface"], edit["field"]) != ("rag_document", "disposition")
            )
        ):
            raise ValueError("editor submission differs from the observed edit")
        report = consulted["report"]
        if report is not None:
            actual = journal.snapshot(
                report["department"],
                int(activity["week"]),
                activity["date"],
                activity["sim_time"],
            )
            bulletin = journal.briefing(
                report["department"],
                int(activity["week"]),
                activity["date"],
                activity["sim_time"],
            )
            if consulted.get("briefing") != bulletin:
                raise ValueError("opening bulletin differs from the frozen register")
            if actual != report:
                raise ValueError(
                    "editor register differs from the as-of department journal"
                )


def read_sessions(root, manifest, edits, activities):
    """Only a validated native journal can add an editor session. Never infer a historical one."""
    if not manifest.get("operations"):
        return {}
    from .person_day import _read_csv
    from .person_day_inputs import _check_coordinates

    check_journal(root, manifest)
    if file_digest(root / TABLE) != manifest.get("editor_actions_sha256"):
        raise ValueError("editor action export differs from the frozen run")
    journal = Journal(
        [json.loads(line) for line in (root / NAME).read_text().splitlines()],
        manifest["operations"]["seed"],
    )
    rows = _read_csv(root / TABLE)
    if len(rows) != manifest["csv_exports"][TABLE]:
        raise ValueError("editor actions count differs from the manifest")
    by_trace = {row["trace_id"]: row for row in activities}
    sessions = defaultdict(list)
    for row in rows:
        key = row["trace_id"]
        if key not in edits or key not in by_trace:
            raise ValueError("editor action without a corresponding edit")
        _check_coordinates(TABLE, row, by_trace[key])
        sessions[key].append(
            dict(
                sequence=int(row["sequence"]),
                operation=row["operation"],
                data=row["data"],
            )
        )
    for trace, edit in edits.items():
        _validate(sessions[trace], edit, by_trace[trace], journal)
    return sessions
