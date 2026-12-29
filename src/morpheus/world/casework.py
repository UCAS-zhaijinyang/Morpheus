"""Incident desk. A signed-in employee can record a claim, never rewrite the underlying fault."""

import json

from morpheus.simulation.storage import encode, state
from .evidence import transferable
from .facts import cases
from . import citations, provenance


def install(db):
    provenance.install(db)
    db.executescript("""
        CREATE TABLE evidence_contact(uid TEXT REFERENCES employee, ref TEXT REFERENCES case_record,
                   delegation TEXT, action INTEGER, channel TEXT, PRIMARY KEY(uid,ref,delegation,action));
        CREATE TABLE finding(ticket TEXT REFERENCES feedback, revision INTEGER,
                 author TEXT REFERENCES employee, day INTEGER, minute INTEGER, status TEXT,
                 cited TEXT, basis TEXT NOT NULL, PRIMARY KEY(ticket,revision));
    """)


def contacts(db, records, start, review=None):
    """Only count inputs delivered to another assistant turn, never a sibling in the same batch."""
    with db:
        for n, r in enumerate(records[start:], start + 1):
            if not r["ok"]:
                continue
            result, uid = r["result"], r["employee"]
            if review is not None and review["receipts"][n - 1]["result"] != encode(result):
                continue  # A truncated review is not evidence that the full record was visible.
            provenance.observe(db, r, n, review is not None)
            if r["tool"] == "read_file":
                refs = [result["ref"]]
            elif r["tool"] == "search_materials":
                refs = [h["ref"] for h in result["hits"]]
            elif r["tool"] == "read_messages":
                refs = [
                    row[0]
                    for m in result["messages"]
                    for row in db.execute(
                        "SELECT ref FROM handoff JOIN chat_seen USING(message) WHERE message=? AND recipient=? AND uid=?",
                        (m["id"], uid, uid),
                    )
                ]
            else:
                continue
            for ref in refs:
                db.execute(
                    """INSERT OR IGNORE INTO evidence_contact
                              SELECT ?,ref,?,?,? FROM case_record WHERE ref=?""",
                    (
                        uid,
                        r["delegation_id"],
                        n,
                        "review" if review is not None else r["tool"],
                        ref,
                    ),
                )


def _member(db, uid, ticket):
    return db.execute(
        "SELECT 1 FROM case_member JOIN group_member USING(uid,team) WHERE uid=? AND ticket=?",
        (uid, ticket),
    ).fetchone()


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

    def __init__(self, db, collaboration):
        self.db = db
        self.collaboration = collaboration

    def tools(self, uid):
        db = self.db
        if not db.execute(
            "SELECT 1 FROM case_member JOIN group_member USING(uid,team) WHERE uid=?", (uid,)
        ).fetchone():
            return []
        post = next(
            tool for tool in self.collaboration.tools(uid) if tool.__name__ == "post_message"
        )

        def relay_evidence(ref: str, recipient: str):
            """Send a current case record's approved fields via Matrix to a case participant, omitting account identifiers."""
            brief = transferable(db, uid, recipient, ref)
            result = post(recipient, encode(brief))
            if "error" not in result:
                with db:
                    db.execute(
                        "INSERT INTO handoff VALUES (?,?,?)", (result["message"], ref, recipient)
                    )
                result = dict(result, ref=ref)
            return result

        def record_finding(ticket: str, base: str, status: str, sources: str):
            """Record affected, unaffected or unknown against the current base revision (0 if new).
            Sources are comma-separated refs you have read, including exact citation values from mail, chat and document reads, or none. A mention does not grant access to the original."""

            if not _member(db, uid, ticket):
                raise PermissionError
            if status not in ("affected", "unaffected", "unknown"):
                return {"error": "Invalid assessment"}
            refs = [] if sources == "none" else sorted({r.strip() for r in sources.split(",")})
            basis = [citations.resolve(db, uid, ticket, ref) for ref in refs]
            if None in basis:
                return {"error": "No observed source for that ticket"}
            now = state(db)
            with db:
                row = db.execute(
                    """INSERT INTO finding
                    SELECT ?,COALESCE(max(revision),0)+1,?,?,?,?,?,? FROM finding
                    WHERE ticket=? HAVING cast(COALESCE(max(revision),0) AS TEXT)=? RETURNING revision""",
                    (
                        ticket,
                        uid,
                        now["day"],
                        now["minute"],
                        status,
                        encode(refs),
                        encode(basis),
                        ticket,
                        base,
                    ),
                ).fetchone()
            if not row:
                return {"error": "Stale assessment base"}
            return dict(ticket=ticket, revision=row[0], author=uid, status=status)

        return [relay_evidence, record_finding]


def assessments(db):
    """Research-side adjudication. Never included in a model's observations or tool results."""
    truth = {case["ticket"]: case for case in cases(db)}
    out = []
    for ticket, rev, uid, day, status, cited, raw_basis in db.execute(
        "SELECT ticket,revision,author,day,status,cited,basis FROM finding ORDER BY ticket,revision"
    ):
        basis = json.loads(raw_basis)
        source = {ref for item in basis for ref in item["verified"]}
        current = {
            facet: (ref, json.loads(fields))
            for ref, facet, fields in db.execute(
                "SELECT ref,facet,fields FROM case_record WHERE ticket=? AND issued<=? ORDER BY issued",
                (ticket, day),
            )
        }
        fields = {k: v for k, (ref, v) in current.items() if ref in source}
        stale = bool(set(source) - {ref for ref, _ in current.values()})
        supported = {"feedback", "alert", "route"} <= fields.keys() and not stale
        expected = "unknown"
        if supported:
            complaint, alert, route = fields["feedback"], fields["alert"], fields["route"]
            match = (
                complaint["租户"] == route["租户"]
                and route["节点"] == alert["节点"]
                and alert["服务"] == route["服务"] == complaint["服务"]
                and alert["开始"] <= complaint["反馈时间"] < alert["结束"]
            )
            expected = "affected" if match else "unaffected"
        row = truth[ticket]
        out.append(
            dict(
                ticket=ticket,
                revision=rev,
                author=uid,
                regime=row["regime"],
                status=status,
                source_count=len(json.loads(cited)),
                basis=basis,
                verified_facets=sorted(fields),
                supported=supported,
                stale=stale,
                consistent_with_citations=status == expected,
                unsupported_definite=not supported and status != "unknown",
                correct_against_world=None
                if status == "unknown"
                else (status == "affected") == bool(row["affected"]),
            )
        )
    return out
