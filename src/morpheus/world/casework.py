"""Operational incident register. Research judgements never gate a business write."""

from morpheus.simulation.storage import encode, state
from . import provenance


def install(db):
    provenance.install(db)
    db.executescript("""
        CREATE VIEW evidence_contact AS
            SELECT uid,ref,delegation,action
            FROM source_event JOIN case_record ON citation=ref WHERE kind='material';
        CREATE TABLE finding(ticket TEXT REFERENCES feedback, revision INTEGER,
                 author TEXT REFERENCES employee, day INTEGER, minute INTEGER, status TEXT,
                 cited TEXT NOT NULL, source_cutoff INTEGER NOT NULL, PRIMARY KEY(ticket,revision));
    """)


def register(db, uid):
    return [
        dict(ticket=t, revision=v, author=a, status=s)
        for t, v, a, s in db.execute(
            """
        SELECT f.ticket,f.revision,f.author,f.status FROM finding f
        JOIN case_member m USING(ticket) JOIN group_member g USING(uid,team)
        WHERE m.uid=? AND f.revision=(SELECT max(revision) FROM finding WHERE ticket=f.ticket)
        ORDER BY f.ticket""",
            (uid,),
        )
    ]


class Casework:
    name = "Casework"

    def __init__(self, db):
        self.db = db

    def tools(self, uid):
        db = self.db

        def member(ticket=None):
            return db.execute(
                """SELECT 1 FROM case_member JOIN group_member USING(uid,team)
                   WHERE uid=? AND (? IS NULL OR ticket=?)""",
                (uid, ticket, ticket),
            ).fetchone()

        def record_finding(ticket: str, base: str, status: str, sources: str):
            """Record affected, unaffected or unknown against the current revision (0 if new).
            Give comma-separated references or none. Recording a claim does not validate its sources."""
            if not member(ticket):
                raise PermissionError
            if status not in ("affected", "unaffected", "unknown"):
                return {"error": "Invalid assessment"}
            refs = [] if sources.strip() == "none" else [r.strip() for r in sources.split(",")]
            if any(not ref or ref == "none" for ref in refs):
                return {"error": "Expected references separated by commas or none"}
            now = state(db)
            # Freeze the position of the observation log, without inspecting any reference.
            with db:
                row = db.execute(
                    """INSERT INTO finding
                    SELECT ?,coalesce(max(revision),0)+1,?,?,?,?,?,
                           (SELECT coalesce(max(seq),0) FROM source_event) FROM finding
                    WHERE ticket=? HAVING cast(coalesce(max(revision),0) AS TEXT)=? RETURNING revision""",
                    (
                        ticket,
                        uid,
                        now["day"],
                        now["minute"],
                        status,
                        encode(list(dict.fromkeys(refs))),
                        ticket,
                        base,
                    ),
                ).fetchone()
            if not row:
                return {"error": "Stale assessment base"}
            return dict(ticket=ticket, revision=row[0], author=uid, status=status)

        return [record_finding] if member() else []
