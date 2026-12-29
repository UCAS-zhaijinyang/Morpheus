"""Voluntary project lessons with a distinct author, reviewer and pinned release."""

from morpheus.world.disclosure import ACCOUNT
from . import releases
from .storage import state
from .snapshot import _meta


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
        self.learning = _meta(db, "normal_config").get("operations", {}).get("learning", False)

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
                if self.learning:
                    notes = releases.release(db)["components"]["Memory"]["definition"]["projects"][
                        team
                    ]
                    if (
                        note in notes
                        or db.execute(
                            """SELECT 1 FROM memory_proposal p
                        JOIN harness_delegation d ON d.delegation_id=p.source
                        WHERE d.work_id=? AND p.note=? AND p.status='pending'""",
                            (team, note),
                        ).fetchone()
                    ):
                        return {"error": "Lesson already published or pending"}
                    if not db.execute(
                        """SELECT 1 FROM publisher p JOIN group_member g ON g.uid=p.employee
                        WHERE p.name='Memory' AND g.team=? AND p.employee<>?""",
                        (team, uid),
                    ).fetchone():
                        return {"error": "No independent project reviewer"}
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
                if self.learning:
                    if uid == author:
                        return {"error": "An independent project reviewer is required"}
                    if not db.execute(
                        """SELECT 1 FROM source_event
                        WHERE uid=? AND kind='proposal' AND citation=?""",
                        (uid, proposal),
                    ).fetchone():
                        return {"error": "Read the pending proposal before reviewing it"}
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


def learning_summary(db):
    """Observe publication, later version pinning, and actual model contact separately."""
    from .storage import encode, require

    proposals = []
    for i, author, team, note, proposal_day, reviewer, status, release, review_day in db.execute("""
        SELECT p.id,d.employee,d.work_id,p.note,p.day,r.employee,p.status,p.published_in,p.review_day
        FROM memory_proposal p JOIN harness_delegation d ON d.delegation_id=p.source
        LEFT JOIN harness_delegation r ON r.delegation_id=p.reviewed_by ORDER BY p.id"""):
        item = dict(
            id=i,
            team=team,
            author=author,
            day=proposal_day,
            reviewer=reviewer,
            status=status,
            release=release,
            review_day=review_day,
        )
        if reviewer:
            require(
                reviewer != author
                and db.execute(
                    """SELECT 1 FROM source_event e
                  JOIN service_action a ON a.delegation_id=e.delegation AND a.ordinal=e.action
                  JOIN service_action r ON r.employee=e.uid AND r.tool='review_memory'
                  WHERE e.kind='proposal' AND e.uid=? AND e.citation=? AND a.seq<r.seq
                  AND r.object_key=? AND r.version='2' AND r.outcome='write'""",
                    (reviewer, str(i), encode(["memory_proposal", str(i)])),
                ).fetchone(),
                "unobserved or self-reviewed lesson",
            )
        if release:
            origin = releases.provenance(db, "Memory", release)
            before = releases.release(db, origin["parent"])["components"]["Memory"]["definition"]
            after = releases.release(db, release)["components"]["Memory"]["definition"]
            require(
                origin["publisher"] == reviewer
                and origin["author"] == author
                and after
                == dict(
                    before, projects={**before["projects"], team: [*before["projects"][team], note]}
                ),
                "lesson publication changed other scopes or authorship",
            )
            # Only count delegations whose pinned definition actually includes this lesson.
            rows = db.execute(
                """SELECT d.delegation_id,d.employee,d.version FROM harness_delegation d
                JOIN harness_manifest m ON d.version=m.version AND m.name='Memory'
                JOIN group_member g ON g.uid=d.employee AND g.team=?
                WHERE m.revision>=? AND d.delegation_id NOT GLOB 'M[0-9]*-*-minutes-*'
                ORDER BY d.delegation_id""",
                (team, origin["revision"]),
            )
            pins = {
                k: uid
                for k, uid, v in rows
                if note
                in releases.release(db, v)["components"]["Memory"]["definition"]["projects"].get(
                    team, ()
                )
            }
            reads = [
                dict(employee=u, delegation=d, day=day, seq=seq)
                for d, u, day, seq in db.execute(
                    """SELECT e.delegation,e.uid,a.day,a.seq FROM source_event e
                    JOIN service_action a ON a.delegation_id=e.delegation AND a.ordinal=e.action
                    WHERE e.kind='lesson' AND e.citation=? ORDER BY a.seq""",
                    (encode([team, note]),),
                )
                if pins.get(d) == u
            ]
            item.update(
                eligible_delegations=len(pins),
                readers=sorted({r["employee"] for r in reads}),
                contacts=reads,
            )
        proposals.append(item)
    versions = [
        dict(
            version=v,
            parent=p,
            author=a,
            publisher=u,
            component=name,
            revision=rev,
            delegations=count,
        )
        for v, p, a, u, name, rev, count in db.execute("""SELECT h.version,h.parent,h.author,h.publisher,
            r.name,r.revision,(SELECT count(*) FROM harness_delegation d WHERE d.version=h.version
                AND d.delegation_id NOT GLOB 'M[0-9]*-*-minutes-*')
            FROM harness_release h JOIN harness_revision r ON r.published_in=h.version
            WHERE h.parent IS NOT NULL ORDER BY h.rowid""")
    ]
    return dict(
        head=releases.release(db)["release"],
        changes=versions,
        proposals=proposals,
        independently_reviewed=sum(bool(p["reviewer"]) for p in proposals),
        published=sum(bool(p["release"]) for p in proposals),
        recalled=sum(bool(p.get("contacts")) for p in proposals),
    )
