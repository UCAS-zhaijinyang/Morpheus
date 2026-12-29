"""Timed facts for ordinary projects. The clock publishes records, never employee tasks."""

from morpheus.simulation.storage import require, state


def validate(cfg, projects):
    growth = cfg["growth"]
    settings = cfg["simulation"]
    require(
        set(growth) == {"events"} and isinstance(growth["events"], list), "invalid growth profile"
    )
    seen = set()
    fields = {"project", "key", "source", "title", "body"}
    for row in growth["events"]:
        require(
            isinstance(row, dict)
            and set(row) == fields | {"day", "round"}
            and all(isinstance(row[k], str) and row[k].strip() for k in fields)
            and row["project"] in projects
            and type(row["day"]) is int
            and 1 <= row["day"] <= settings["days"]
            and type(row["round"]) is int
            and 1 <= row["round"] <= settings["rounds_per_day"],
            "invalid business publication",
        )
        slot = (row["project"], row["key"], row["day"], row["round"])
        require(slot not in seen, "duplicate business publication")
        seen.add(slot)


def check_horizon(growth, days, rounds):
    if growth:
        require(
            all(r["round"] <= rounds for r in growth["events"] if r["day"] <= days),
            "selected rounds would skip a business publication",
        )


def install(db):
    db.execute("""CREATE TABLE business_publication(
        ref TEXT PRIMARY KEY REFERENCES material, day INTEGER NOT NULL, turn INTEGER NOT NULL,
        team TEXT NOT NULL REFERENCES project, stream TEXT NOT NULL, source TEXT NOT NULL,
        UNIQUE(team,stream,day,turn))""")


def advance(db, events, day, turn):
    require(day == state(db)["day"] and day > 0 and turn > 0, "invalid publication clock")
    with db:
        for row in events:
            if (row["day"], row["round"]) != (day, turn):
                continue
            team, key = row["project"], row["key"]
            previous = db.execute(
                """SELECT id,revision FROM business_publication JOIN material USING(ref)
                   WHERE team=? AND stream=? ORDER BY revision DESC LIMIT 1""",
                (team, key),
            ).fetchone()
            if previous:
                rid, revision = previous[0], previous[1] + 1
            else:
                number = db.execute("SELECT count(DISTINCT id)+1 FROM material").fetchone()[0]
                rid, revision = f"R{number:09d}", 1
            ref = f"{rid}@{revision}"
            db.execute(
                """INSERT INTO material SELECT ?,?,?,lead,?,? FROM project WHERE team=?""",
                (ref, rid, revision, row["title"], row["body"], team),
            )
            db.execute("INSERT INTO library_scope VALUES (?,?)", (ref, team))
            db.execute(
                "INSERT INTO reader SELECT uid,? FROM group_member WHERE team=?", (ref, team)
            )
            db.execute(
                "INSERT INTO business_publication VALUES (?,?,?,?,?,?)",
                (ref, day, turn, team, key, row["source"]),
            )


def notices(db, uid, day, turn):
    return [
        dict(ref=ref, title=title, source=source, project=project)
        for ref, title, source, project in db.execute(
            """SELECT ref,title,source,team FROM business_publication JOIN current_material USING(ref)
               WHERE employee=? AND day=? AND turn=? ORDER BY ref""",
            (uid, day, turn),
        )
    ]


def summary(db):
    count, distinct = db.execute(
        "SELECT count(*),count(DISTINCT id) FROM business_publication JOIN material USING(ref)"
    ).fetchone()
    return dict(published=count, streams=distinct, revisions=count - distinct)


def contacts(db):
    """Version contacts from successful assistant turns, including full-text search hits."""
    seen, revisited = set(), set()
    versions = {}
    for uid, ref, resource, revision in db.execute(
        """SELECT e.uid,p.ref,m.id,m.revision FROM business_publication p
           JOIN material m USING(ref) JOIN source_event e ON e.citation=p.ref
           WHERE e.kind='material' ORDER BY e.seq"""
    ):
        if (uid, ref) in seen:
            continue
        seen.add((uid, ref))
        key = uid, resource
        if key in versions and versions[key] < revision:
            revisited.add((uid, ref))
        versions[key] = min(revision, versions.get(key, revision))
    return dict(
        versions_seen=len({ref for _, ref in seen}),
        reader_versions=len(seen),
        after_earlier_version=len(revisited),
    )
