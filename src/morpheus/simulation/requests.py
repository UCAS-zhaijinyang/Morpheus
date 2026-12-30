"""Project requests are explicit commitments. A meeting or a file alone cannot create one."""

from collections import Counter

from morpheus.world.disclosure import project_text
from . import releases, resources
from .storage import encode, state


def install(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS work_request(
          id INTEGER PRIMARY KEY, team TEXT NOT NULL REFERENCES project(team),
          requester TEXT NOT NULL REFERENCES employee, assignee TEXT NOT NULL REFERENCES employee,
          objective TEXT NOT NULL, reference TEXT, due_day INTEGER, opened INTEGER NOT NULL,
          UNIQUE(team,objective), CHECK(requester<>assignee));
        CREATE TABLE IF NOT EXISTS work_revision(
          id INTEGER REFERENCES work_request, revision INTEGER, status TEXT NOT NULL,
          day INTEGER NOT NULL, delegation TEXT NOT NULL REFERENCES harness_delegation,
          deliverable TEXT, note TEXT, PRIMARY KEY(id,revision));
        CREATE VIEW IF NOT EXISTS work_request_head AS
          SELECT r.*,v.revision,v.status,v.day,v.deliverable,v.note
          FROM work_request r JOIN work_revision v USING(id)
          WHERE v.revision=(SELECT max(revision) FROM work_revision WHERE id=r.id);
    """)


def _rows(db, uid, team=None):
    cursor = db.execute(
        """SELECT w.* FROM work_request_head w JOIN group_member USING(team)
           WHERE uid=? AND (? IS NULL OR team=?) ORDER BY team,id""",
        (uid, team, team),
    )
    fields = [col[0] for col in cursor.description]
    return [dict(zip(fields, row)) for row in cursor]


def totals(db, uid):
    """Include closed work. A zero at the observation boundary is authoritative."""
    return dict(
        db.execute(
            """SELECT g.team,count(w.id) FROM group_member g
           LEFT JOIN work_request w ON g.team=w.team
           WHERE g.uid=? GROUP BY g.team ORDER BY g.team""",
            (uid,),
        )
    )


def visible(db, uid):
    """Project commitments remain visible across days. The tool lists older closed items too."""
    today, teams = state(db)["day"], {}
    for row in _rows(db, uid):
        if row["status"] not in {"completed", "declined"} or row["day"] == today:
            teams.setdefault(row["team"], []).append(row)
    return teams


def _resource(db, team, ref):
    parsed = resources.identity(ref)
    if not parsed:
        return None
    (kind, scope, name), version = parsed
    if kind == "document" and scope == team:
        table, keys = "shared_doc", "team=? AND title=?"
    elif kind == "file" and scope == "project/" + team:
        table, keys = "workspace_file", "space=? AND filename=?"
    else:
        return None
    if db.execute(
        f"SELECT 1 FROM {table} WHERE {keys} AND CAST(revision AS TEXT)=?",
        (scope, name, version),
    ).fetchone():
        return encode(parsed[0]), version


def _reference(db, team, ref):
    """A read-only company source can motivate work but cannot be submitted as new work."""
    return (
        _resource(db, team, ref)
        or db.execute(
            """SELECT 1 FROM library_scope s JOIN material m USING(ref)
           WHERE s.team=? AND s.ref=? AND NOT EXISTS (
               SELECT 1 FROM group_member g WHERE g.team=s.team AND NOT EXISTS (
                   SELECT 1 FROM accessible a WHERE a.ref=s.ref AND a.employee=g.uid))""",
            (team, ref),
        ).fetchone()
    )


def _proof(db, row, actor, ref, *, submitting):
    """Require a new confirmed write, or an actual body received after submission."""
    team = row["team"]
    identity = _resource(db, team, ref)
    if not identity:
        return False
    # A version of a minutes document cannot be repurposed as a work product.
    if any(
        resources.identity(m)[0] == resources.identity(ref)[0]
        for (m,) in db.execute(
            "SELECT minutes_ref FROM project_session WHERE team=? AND minutes_ref IS NOT NULL",
            (team,),
        )
    ):
        return False
    key = encode(["work_request", row["id"]])
    previous = db.execute(
        "SELECT seq FROM service_action WHERE object_key=? AND version=? AND outcome='write'",
        (key, str(row["revision"])),
    ).fetchone()
    if not previous:
        return False
    params = (previous[0], team, actor)
    if submitting:
        return db.execute(
            """SELECT 1 FROM service_action WHERE seq>? AND work_id=? AND employee=?
               AND outcome='write' AND object_key=? AND version=?""",
            (*params, *identity),
        ).fetchone()
    return db.execute(
        """SELECT 1 FROM source_event e JOIN service_action a
           ON a.delegation_id=e.delegation AND a.ordinal=e.action
           WHERE a.seq>? AND a.work_id=? AND a.employee=? AND a.outcome='read'
           AND e.uid=a.employee AND e.citation=? AND e.kind='channel'""",
        (*params, ref),
    ).fetchone()


class WorkRequests:
    name = "Collaboration"

    def __init__(self, db, team, delegation_id, *, traceable=False):
        self.db, self.team, self.source = db, team, delegation_id
        self.traceable = traceable

    def tools(self, uid):
        db, team, source = self.db, self.team, self.source

        def authorized():
            return db.execute(
                """SELECT 1 FROM harness_delegation d JOIN group_member g
                   ON d.employee=g.uid AND d.work_id=g.team
                   WHERE d.delegation_id=? AND d.work_id=? AND d.employee=?""",
                (source, team, uid),
            ).fetchone()

        def member(person):
            return db.execute(
                "SELECT 1 FROM group_member WHERE team=? AND uid=?", (team, person)
            ).fetchone()

        def append(row, status, deliverable=None, note=None):
            result = {k: row[k] for k in ("id", "team", "requester", "assignee")}
            revision = row["revision"] + 1
            db.execute(
                "INSERT INTO work_revision VALUES (?,?,?,?,?,?,?)",
                (row["id"], revision, status, state(db)["day"], source, deliverable, note),
            )
            return dict(result, revision=revision, status=status, deliverable=deliverable)

        def list_work_requests():
            """List this project's work requests, current revision, status and exact refs."""
            if not authorized():
                raise PermissionError
            rows = _rows(db, uid, team)
            if not self.traceable:
                return dict(team=team, requests=rows)
            for row in rows:
                changes = db.execute(
                    """SELECT revision,day,status,deliverable,note FROM work_revision
                       WHERE id=? ORDER BY revision""",
                    (row["id"],),
                )
                fields = [col[0] for col in changes.description]
                row["history"] = [dict(zip(fields, revision)) for revision in changes]
            return dict(
                team=team,
                complete=True,
                scope=(
                    "All employee work requests in this project, including closed items and "
                    "all revisions. An empty list means none were created. Archive requests "
                    "are separate and have no assignee or due day."
                ),
                requests=rows,
            )

        if self.traceable:
            list_work_requests.__doc__ = (
                "List all employee work requests and revision histories in this project, "
                "including closed requests. Excludes archive requests."
            )

        def create_work_request(
            assignee: str, objective: str, reference: str = "none", due_day: str = "none"
        ):
            """Ask another project member to deliver a specific outcome. Optional reference is an exact shared project material, doc (including minutes) or file ref. Optional due_day is a workday number. Omit unused fields or use none."""
            with releases._atomic(db):
                if not authorized() or not member(assignee) or uid == assignee:
                    return {"error": "Expected another member of this project"}
                objective = objective.strip()
                if not objective:
                    return {"error": "Missing work objective"}
                if not project_text(db, team, objective):
                    return {"error": "Use only references visible to this project"}
                day = state(db)["day"]
                if due_day != "none" and not (
                    due_day.isascii()
                    and due_day.isdigit()
                    and len(due_day) <= 5
                    and int(due_day) >= day
                ):
                    return {"error": "Invalid due day"}
                if reference != "none" and not _reference(db, team, reference):
                    return {
                        "error": "Use an exact material, document or file reference shared by this project"
                    }
                item = db.execute(
                    """INSERT INTO work_request VALUES (NULL,?,?,?,?,?,?,?)
                       ON CONFLICT(team,objective) DO NOTHING RETURNING id""",
                    (
                        team,
                        uid,
                        assignee,
                        objective,
                        None if reference == "none" else reference,
                        None if due_day == "none" else int(due_day),
                        day,
                    ),
                ).fetchone()
                if not item:
                    return {"error": "Work already requested in this project"}
                return append(
                    dict(id=item[0], team=team, requester=uid, assignee=assignee, revision=0),
                    "requested",
                )

        def update_work_request(
            id: str, base: str, action: str, deliverable: str = "none", note: str = "none"
        ):
            """Use request id and current revision as base. Assignee: accept, decline or submit an exact project doc/file ref you wrote after acceptance or revision request. Requester: read the submitted version, then complete or revise. Optional note gives reasons. Omit unused fields or use none."""
            with releases._atomic(db):
                if not authorized():
                    raise PermissionError
                row = next((r for r in _rows(db, uid, team) if str(r["id"]) == id), None)
                if not row or not all(member(row[k]) for k in ("requester", "assignee")):
                    return {"error": "No available request in this project"}
                if str(row["revision"]) != base:
                    return {"error": "Stale work request revision"}
                if note != "none" and not project_text(db, team, note):
                    return {"error": "Use only references visible to this project"}
                allowed = {}
                if uid == row["assignee"]:
                    if row["status"] == "requested":
                        allowed = {"accept": "accepted", "decline": "declined"}
                    elif row["status"] in ("accepted", "revision_requested"):
                        allowed = {"submit": "submitted"}
                elif uid == row["requester"] and row["status"] == "submitted":
                    allowed = {"revise": "revision_requested", "complete": "completed"}
                if action not in allowed:
                    return {"error": "Action not allowed for this role and request status"}
                ref = row["deliverable"]
                if action == "submit":
                    ref = deliverable
                    if not _proof(db, row, uid, ref, submitting=True):
                        return {
                            "error": "Write a new project file or document and submit its exact ref"
                        }
                elif deliverable != "none" and deliverable != ref:
                    return {"error": "Unexpected deliverable"}
                if action in ("complete", "revise") and not _proof(
                    db, row, uid, ref, submitting=False
                ):
                    return {"error": "Read the submitted version before reviewing it"}
                return append(row, allowed[action], ref, None if note == "none" else note.strip())

        return (
            [list_work_requests, create_work_request, update_work_request] if authorized() else []
        )


def summary(db, after=0):
    """Distinct items changed after the cutoff. Pending is a stock at the end of the run."""
    events = db.execute(
        """SELECT r.id,v.status,v.day>r.opened,
                  EXISTS(SELECT 1 FROM project_session s WHERE s.team=r.team AND s.minutes_ref=r.reference)
           FROM work_request r JOIN work_revision v USING(id) WHERE v.day>? ORDER BY r.id,v.revision""",
        (after,),
    ).fetchall()
    transitions = Counter(row[1] for row in events)
    return dict(
        created=transitions["requested"],
        transitions=dict(transitions),
        unique_items=len({r[0] for r in events}),
        linked=sum(status == "requested" and linked for _, status, _, linked in events),
        cross_day=len({i for i, _, later, _ in events if later}),
        pending_end=db.execute(
            "SELECT count(*) FROM work_request_head WHERE status NOT IN ('completed','declined')"
        ).fetchone()[0],
        completed=transitions["completed"],
    )
