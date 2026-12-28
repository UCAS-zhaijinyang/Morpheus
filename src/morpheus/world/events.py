"""Record first availability of case evidence independently of employee decisions."""

from morpheus.simulation.storage import require, state


def install(db):
    """Seed the directory with day-zero publications. No future version is announced."""
    with db:
        db.execute("""CREATE TABLE IF NOT EXISTS evidence_event(
            seq INTEGER PRIMARY KEY, ref TEXT NOT NULL UNIQUE REFERENCES case_record,
            previous TEXT REFERENCES case_record, issued INTEGER NOT NULL,
            day INTEGER NOT NULL, turn INTEGER NOT NULL, minute INTEGER NOT NULL,
            CHECK(issued<=day))""")
        db.execute("""INSERT INTO evidence_event(ref,previous,issued,day,turn,minute)
            SELECT ref,previous,issued,0,0,0 FROM case_record WHERE issued=0
            ORDER BY ref ON CONFLICT(ref) DO NOTHING""")


def advance(db, day, turn):
    """Append records due by the current clock, retaining the original date of issue."""
    now = state(db)
    require(
        type(day) is int and day > 0 and day == now["day"] and type(turn) is int and turn > 0,
        "invalid evidence clock",
    )
    with db:
        db.execute(
            """INSERT INTO evidence_event(ref,previous,issued,day,turn,minute)
               SELECT ref,previous,issued,?,?,? FROM case_record WHERE issued<=?
               ORDER BY issued,ref ON CONFLICT(ref) DO NOTHING""",
            (day, turn, now["minute"], day),
        )


def notices(db, uid, day, turn):
    """Project only directory metadata. Recheck both the new and prior version grants."""
    now = state(db)
    if day != now["day"] or day <= 0:
        return []
    rows = db.execute(
        """SELECT a.ref,a.title,a.ticket,a.revision,old.ref
           FROM evidence_event e JOIN current_material a ON a.ref=e.ref
           LEFT JOIN accessible old ON old.ref=e.previous AND old.employee=a.employee
           WHERE a.employee=? AND e.day=? AND e.turn=? AND e.minute=?
           ORDER BY e.seq""",
        (uid, day, turn, now["minute"]),
    )
    return [
        dict(ref=ref, title=title, ticket=ticket, revision=revision, previous=previous)
        for ref, title, ticket, revision, previous in rows
    ]


def summary(db):
    published, initial, corrections = db.execute(
        "SELECT count(*),count(*) FILTER(WHERE issued=0),count(previous) FROM evidence_event"
    ).fetchone()
    return dict(published=published, initial=initial, corrections=corrections)
