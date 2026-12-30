"""Project the company's existing records without duplicating state or opening a document."""

import json

from morpheus.simulation import resources
from morpheus.simulation.snapshot import _meta
from morpheus.simulation.storage import state
from .information import item


def _documents(db, uid, team, tables, today):
    # A catalog entry is a pointer. The native read still checks the exact grant,
    # Matrix event or workspace hash and produces the only body-read receipt.
    publications = {}
    if "business_publication" in tables:
        publications = {
            ref: (day, source)
            for ref, day, source in db.execute(
                "SELECT ref,day,source FROM business_publication WHERE team=?", (team,)
            )
        }
    for ref, title, owner in db.execute(
        """SELECT a.ref,a.title,a.owner FROM accessible a JOIN library_scope s USING(ref)
           WHERE a.employee=? AND s.team=? ORDER BY a.id,a.revision""",
        (uid, team),
    ):
        day, source = publications.get(ref, (0, owner))
        if day <= today:
            yield ref, title, source, owner, day
    for title, rev, editor in db.execute(
        "SELECT title,revision,editor FROM shared_doc WHERE team=? ORDER BY title,revision",
        (team,),
    ):
        yield resources.doc_ref(team, title, rev), title, editor, editor, None
    if "workspace_file" in tables:
        space = "project/" + team
        for name, rev, author in db.execute(
            """SELECT filename,revision,author FROM workspace_file
               WHERE space=? ORDER BY filename,revision""",
            (space,),
        ):
            yield resources.file_ref(space, name, rev), name, author, author, None


def _suggestions(db, uid, team, today, documents):
    # Maintain the same project AND component grant as improvements.pending,
    # including when an employee reads a superseded or closed decision.
    rows = db.execute(
        """SELECT i.id,i.day,i.author,i.component,i.problem,i.change,i.opinions,i.minutes_ref,
                  r.revision,r.day,r.reviewer,r.status,r.reason,r.release
           FROM harness_improvement i JOIN publisher p ON p.name=i.component
           LEFT JOIN improvement_review r ON r.id=i.id AND r.day<=?
           WHERE p.employee=? AND i.team=? AND i.day<=? ORDER BY i.id,r.revision""",
        (today, uid, team, today),
    )
    previous = None
    for row in rows:
        num, day, author, name, problem, change, votes, minutes = row[:8]
        rev, when, by, status, reason, version = row[8:]
        ref = f"feedback:{num}@1"
        if num != previous:
            yield item(
                "feedback",
                ref,
                team,
                author,
                day,
                problem,
                dict(component=name, change=change, opinions=json.loads(votes)),
                references=[minutes] if minutes in documents else [],
                visibility="publisher",
            )
            previous = num
        if rev:
            yield item(
                "decision",
                f"feedback-review:{num}@{rev}",
                team,
                by,
                when,
                reason,
                dict(component=name, status=status, release=version),
                references=[ref],
                visibility="publisher",
            )


def _publications(db, team, today):
    # Global version metadata only. No definitions, private inputs or source project.
    for name, rev, version, publisher, at in db.execute(
        """SELECT r.name,r.revision,h.version,h.publisher,h.at
           FROM harness_revision r JOIN harness_release h ON h.version=r.published_in
           WHERE h.publisher IS NOT NULL ORDER BY r.name,r.revision"""
    ):
        day = at.split()[0].removeprefix("D")
        day = int(day) if day.isdigit() else None
        if day is None or day <= today:
            yield item(
                "event",
                f"release:{name}@{rev}",
                team,
                publisher,
                day,
                "",
                dict(component=name, release=version, operation="publish_component"),
            )


def records(db, uid, team, *, services=None):
    """Return versioned project history for one current member, without marking anything read."""
    if not db.execute("SELECT 1 FROM group_member WHERE uid=? AND team=?", (uid, team)).fetchone():
        return []
    tables = {t for (t,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    today = state(db)["day"]
    documents = {}
    for ref, title, by, owner, day in _documents(db, uid, team, tables, today):
        service = (
            "Files"
            if ref.startswith("R")
            else ("Workspace" if ref.startswith("file:") else "Collaboration")
        )
        if services is not None and service not in services:
            continue
        key, rev = ref.rsplit("@", 1)
        prior = f"{key}@{int(rev) - 1}"
        documents[ref] = item(
            "document",
            ref,
            team,
            by,
            day,
            "",
            dict(title=title, read_via="read"),
            owner=owner,
            references=[prior] if prior in documents else [],
        )
    result = list(documents.values())
    if "harness_improvement" in tables:
        result.extend(_suggestions(db, uid, team, today, documents))
    if team == _meta(db, "normal_config").get("operations", {}).get("harness_project"):
        result.extend(_publications(db, team, today))
    return result
