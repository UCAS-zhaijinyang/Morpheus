"""Rebuild only private, disposable backends. Never issue a model or employee call here."""

from collections import Counter
import json

from . import correspondence
from .snapshot import fingerprint
from .storage import addresses, digest, encode, require


_GIT = {"open_issue", "comment_issue", "commit_code", "open_pull", "review_pull"}


def check_links(db, tape):
    """A partial remote write cannot be carried forward as a verified local object."""
    expected = Counter(
        ("CalDAV.book" if kind == "meeting" else "Matrix.post", remote)
        for kind, remote in db.execute("SELECT kind,remote_id FROM service_event")
    )
    observed = Counter()
    for row in tape:
        method = row["kind"]
        if method not in {"Matrix.post", "CalDAV.book"}:
            continue
        result = row.get("value")
        require(
            isinstance(result, dict) and "error" not in result and result.get("event_id"),
            "unresolved collaboration write",
        )
        observed[method, result["event_id"]] += 1
    require(expected == observed, "collaboration receipts differ")


def _writes(db, events):
    jobs = {e["job"]["delegation_id"]: e["job"] for e in events if "job" in e}
    for key, n, tool, status, token in db.execute(
        "SELECT delegation_id,ordinal,tool,outcome,fingerprint FROM service_action ORDER BY seq"
    ):
        if tool not in _GIT:
            continue
        row = jobs[key]["records"][n - 1]
        require(token == digest(row), "Gitea action differs")
        if status == "write":
            yield row
        elif status == "failed":
            error = str(row["result"].get("error", ""))
            require(
                not any(
                    k in error for k in ("unknown", "Unverified", "could not be verified", "HTTP 5")
                ),
                "unresolved Gitea mutation",
            )


def inventory(db, events):
    """Logical objects expected at a verified day boundary, independent of temporary IDs."""
    require(
        not db.execute("SELECT 1 FROM correspondence WHERE status='unknown'").fetchone(),
        "unresolved mail delivery",
    )
    counts = {}
    for table in ("chat", "shared_doc", "meeting", "workspace_file", "workspace_share"):
        counts[table] = db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
    counts["mail"], counts["opened"] = db.execute(
        "SELECT count(*),count(opened) FROM correspondence WHERE status='delivered'"
    ).fetchone()
    counts["gitea"] = dict(Counter(r["tool"] for r in _writes(db, events)))
    return counts


def _collaboration(db, matrix, calendar, teams):
    seen = Counter()
    for kind, key, original in db.execute("SELECT * FROM service_event ORDER BY rowid"):
        if kind == "meeting":
            author, team, day, minute, duration, topic = db.execute(
                "SELECT creator,team,day,minute,duration,topic FROM meeting WHERE id=?", (key,)
            ).fetchone()
            item = calendar.book(author, teams[team], day, minute, duration, topic)
            require(
                "error" not in item and item["event_id"] == original, "calendar history differs"
            )
            seen["meeting"] += 1
            continue
        if kind == "chat":
            author, target, text = db.execute(
                "SELECT sender,destination,body FROM chat WHERE id=?", (key,)
            ).fetchone()
            seen["chat"] += 1
        else:
            require(kind == "doc", "unknown service event")
            target, title, rev = json.loads(key)
            author, body = db.execute(
                "SELECT editor,body FROM shared_doc WHERE team=? AND title=? AND revision=?",
                (target, title, rev),
            ).fetchone()
            text = encode(dict(team=target, title=title, revision=rev, editor=author, body=body))
            seen["shared_doc"] += 1
        reader = next((u for u in teams.get(target, [target]) if u != author), author)
        matrix.restore(original, author, target, text, reader)
    return seen


def _mail(db, mailbox):
    users = addresses(db)
    rows = correspondence.Correspondence(db, mailbox)._rows("status='delivered'")
    for row in rows:
        sender, recipient = users[row["sender"]], users[row["recipient"]]
        require(
            sender == row["sender_address"] and recipient == row["recipient_address"],
            "changed mailbox owner",
        )
        receipt = mailbox.send(sender, recipient, correspondence._wire(row))
        require(receipt["code"] == 250, "could not restore local inbox")
        opened = bool(row["opened"])
        hit = mailbox.inspect(recipient, row["message_id"], mark_read=opened)
        require(correspondence._matches(row, hit, opened), "mail content, UID or flag differs")
    return len(rows), sum(bool(r["opened"]) for r in rows)


def rebuild(db, parent, matrix, calendar, mailbox, repo, teams):
    """The original ledger, model evidence, grants and unread rows must stay untouched."""
    events = parent["run"]["events"]
    expected = inventory(db, events)
    counts = _collaboration(db, matrix, calendar, teams)
    require(
        all(counts[k] == expected[k] for k in ("chat", "shared_doc", "meeting")),
        "missing collaboration history",
    )
    require(_mail(db, mailbox) == (expected["mail"], expected["opened"]), "missing mail")
    for row in _writes(db, events):
        tools = {fn.__name__: fn for fn in repo.tools(row["employee"])}
        require(
            row["tool"] in tools and tools[row["tool"]](**row["args"]) == row["result"],
            "Gitea receipts differ after restoration",
        )
    require(fingerprint(db) == parent["run"]["database"], "restore changed business state")
    return expected
