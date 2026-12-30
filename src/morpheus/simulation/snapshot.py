"""Project an authorized employee view and fingerprint a simulation snapshot."""

import json
from pathlib import Path
import sqlite3

from morpheus.world import feedback
from .resources import catalog, enabled
from .storage import digest


def _meta(db, key):
    return json.loads(db.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()[0])


def _column(db, query, *args):
    return [row[0] for row in db.execute(query, args)]


def read_material(db, employee, ref):
    """Require both a grant and an exact revision, even for a project coordinator."""
    row = db.execute(
        "SELECT content FROM accessible WHERE employee=? AND ref=?",
        (employee, ref),
    ).fetchone()
    if row is None:
        raise PermissionError("no readable material at the requested revision")
    return row[0]


def employee_view(db, employee, *, services=None):
    """An allowlisted projection for one employee, never a database handle for the model."""
    row = db.execute(
        "SELECT department,role,mailbox,duty,preferences FROM employee WHERE id=?",
        (employee,),
    ).fetchone()
    if row is None:
        raise PermissionError("not a member of this company")
    department, role, mailbox, duty, preferences = row

    view = {
        "id": employee,
        "company": _meta(db, "company"),
        "workday": _meta(db, "day"),
        "department": department,
        "role": role,
        "mailbox": mailbox,
        "duty": duty,
        "preferences": json.loads(preferences),
        "projects": {
            team: dict(
                goal=goal,
                lead=lead,
                members=_column(db, "SELECT uid FROM group_member WHERE team=? ORDER BY uid", team),
            )
            for team, goal, lead in db.execute(
                "SELECT team,goal,lead FROM project JOIN group_member USING(team) WHERE uid=? ORDER BY team",
                (employee,),
            )
        },
        "collaborators": _column(
            db, "SELECT peer FROM collaborator WHERE employee=? ORDER BY peer", employee
        ),
        "readable": catalog(db, employee, services),
        "harness": {
            "release": _meta(db, "harness_release"),
            "components": dict(db.execute("SELECT name,revision FROM component ORDER BY name")),
            "can_publish": _column(
                db, "SELECT name FROM publisher WHERE employee=? ORDER BY name", employee
            ),
        },
    }

    ops = _meta(db, "normal_config").get("operations", {})
    if team := ops.get("harness_project"):
        contacts = {}
        for name, uid in db.execute(
            """SELECT name,employee FROM publisher JOIN group_member ON uid=employee
               WHERE team=? ORDER BY name,employee""",
            (team,),
        ):
            contacts.setdefault(name, []).append(uid)
        view["harness"]["feedback"] = dict(
            project=team, contacts=contacts, subject_prefix="[Harness]"
        )
    if ops.get("learning"):
        view["harness"]["practice_review"] = {
            team: _column(
                db,
                """SELECT employee FROM publisher JOIN group_member ON employee=uid
                     WHERE name='Memory' AND team=? ORDER BY employee""",
                team,
            )
            for team in view["projects"]
        }
    if "feedback" in ops and (services is None or "Files" in enabled(services)):
        if records := feedback.catalog(db, ops["feedback"], employee):
            view["requestable_records"] = records
    return view


def schema(db):
    """Views enforce readership. Indexes and triggers also matter to future writes."""
    return digest(
        list(db.execute("SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name"))
    )


def fingerprint(db):
    """Canonicalize logical contents rather than SQLite pages, file paths or wall time."""
    tables = db.execute("SELECT name,sql FROM sqlite_master WHERE type='table' ORDER BY name")
    rows = {}
    for name, ddl in tables:
        identifier = name.replace('"', '""')
        rows[name] = [ddl, sorted(db.execute(f'SELECT * FROM "{identifier}"').fetchall())]
    return digest(rows)


def open_snapshot(path: Path):
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
