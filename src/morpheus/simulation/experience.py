"""Voluntary project lessons with a distinct author, reviewer and pinned release."""

from morpheus.world.disclosure import ACCOUNT
from . import releases
from .storage import state


def install(db):
    # The immutable delegation supplies the author, project and source release.
    db.execute("""CREATE TABLE IF NOT EXISTS memory_proposal(
        id INTEGER PRIMARY KEY, source TEXT NOT NULL REFERENCES harness_delegation,
        note TEXT NOT NULL, day INTEGER NOT NULL, minute INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','published','rejected')),
        reviewed_by TEXT REFERENCES harness_delegation, review_day INTEGER, review_minute INTEGER,
        published_in TEXT REFERENCES harness_release, UNIQUE(source,note))""")


def pending(db, uid):
    """Only reviewers see counts, with neither note contents nor an assigned task."""
    return dict(
        db.execute(
            """
        SELECT d.work_id,count(*) FROM memory_proposal p
        JOIN harness_delegation d ON d.delegation_id=p.source
        JOIN group_member g ON g.team=d.work_id
        JOIN publisher a ON a.employee=g.uid AND a.name='Memory'
        WHERE g.uid=? AND p.status='pending' GROUP BY d.work_id ORDER BY d.work_id
        """,
            (uid,),
        )
    )


class Experience:
    name = "Maintenance"

    def __init__(self, db, delegation_id):
        self.db, self.delegation_id = db, delegation_id

    def tools(self, uid):
        db, source = self.db, self.delegation_id

        def project(*, review=False):
            row = db.execute(
                """SELECT d.work_id FROM harness_delegation d
                   JOIN group_member g ON g.uid=d.employee AND g.team=d.work_id
                   WHERE d.delegation_id=? AND d.employee=?""",
                (source, uid),
            ).fetchone()
            if not row or (review and not can_review()):
                raise PermissionError
            return row[0]

        def can_review():
            return db.execute(
                "SELECT 1 FROM publisher WHERE employee=? AND name='Memory'", (uid,)
            ).fetchone()

        def propose_memory(note: str):
            """Suggest a reusable lesson from this delegation for its project. Pending notes are not shared Memory."""
            note = note.strip()
            if not note or ACCOUNT.search(note):
                return {"error": "Invalid project lesson or private account identifier"}
            with releases._atomic(db):
                team = project()
                now = state(db)
                row = db.execute(
                    """INSERT INTO memory_proposal(source,note,day,minute) VALUES (?,?,?,?)
                       ON CONFLICT(source,note) DO NOTHING RETURNING id""",
                    (source, note, now["day"], now["minute"]),
                ).fetchone()
                if not row:
                    return {"error": "Lesson already submitted by this delegation"}
                available = db.execute(
                    """SELECT 1 FROM publisher p JOIN group_member g ON g.uid=p.employee
                       WHERE p.name='Memory' AND g.team=?""",
                    (team,),
                ).fetchone()
            return dict(
                proposal=str(row[0]),
                revision=1,
                name="Memory",
                team=team,
                author=uid,
                source=source,
                status="pending",
                review_available=bool(available),
            )

        def list_memory_proposals():
            """List pending lessons in this delegation's project and the current release for review."""
            team = project(review=True)
            rows = db.execute(
                """SELECT p.id,d.employee,p.source,p.note,p.day,p.minute
                   FROM memory_proposal p JOIN harness_delegation d ON d.delegation_id=p.source
                   WHERE d.work_id=? AND p.status='pending' ORDER BY p.id""",
                (team,),
            )
            return dict(
                team=team,
                base=releases.release(db)["release"],
                proposals=[
                    dict(proposal=str(i), author=a, source=s, note=n, day=d, minute=m)
                    for i, a, s, n, d, m in rows
                ],
            )

        def review_memory(proposal: str, decision: str, base: str):
            """Publish or reject a pending project lesson. Use publish or reject and the exact current base release."""
            if decision not in {"publish", "reject"}:
                return {"error": "Expected publish or reject"}
            with releases._atomic(db):
                team = project(review=True)
                proposal_row = db.execute(
                    """SELECT p.source,d.employee,p.note FROM memory_proposal p
                       JOIN harness_delegation d ON d.delegation_id=p.source
                       WHERE CAST(p.id AS TEXT)=? AND d.work_id=? AND p.status='pending'""",
                    (proposal, team),
                ).fetchone()
                if not proposal_row:
                    return {"error": "No pending proposal in this project"}
                origin, author, note = proposal_row
                current = releases.release(db)
                if current["release"] != base:
                    return {"error": "Stale release. Inspect pending proposals again."}
                now = state(db)
                version = None
                if decision == "publish":
                    memory = current["components"]["Memory"]["definition"]
                    entries = memory.get("projects", {}).get(team)
                    if entries is None or note in entries or ACCOUNT.search(note):
                        return {"error": "Lesson unavailable or already in project memory"}
                    # Carry forward the global scope and update exactly one project.
                    version = releases.publish(
                        db,
                        uid,
                        "Memory",
                        base,
                        {"entries": memory["entries"], "projects": {team: [*entries, note]}},
                        author=author,
                        at=f"D{now['day']} {now['minute']}",
                    )
                status = "published" if version else "rejected"
                db.execute(
                    """UPDATE memory_proposal SET status=?,reviewed_by=?,review_day=?,
                       review_minute=?,published_in=? WHERE id=?""",
                    (status, source, now["day"], now["minute"], version, proposal),
                )
            return dict(
                proposal=proposal,
                revision=2,
                name="Memory",
                component="Memory",
                team=team,
                author=author,
                source=origin,
                status=status,
                reviewer=uid,
                publisher=uid if version else None,
                release=version,
            )

        if can_review():
            return [propose_memory, list_memory_proposals, review_memory]
        return [propose_memory]
