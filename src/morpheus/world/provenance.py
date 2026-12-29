"""Immutable channel versions, sender-side references and actual recipient contact.

A citation identifies a message or a document revision. Its author's access to a
mentioned record is research metadata, never a grant or a fact shown to the reader.
"""

import re

from morpheus.simulation.storage import require, state


def install(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS direct_contact(
            uid TEXT REFERENCES employee, ref TEXT REFERENCES material,
            delegation TEXT, action INTEGER, viewer TEXT, PRIMARY KEY(uid,ref));
        CREATE TABLE IF NOT EXISTS channel_record(
            citation TEXT PRIMARY KEY, channel TEXT, author TEXT REFERENCES employee,
            subject TEXT, body TEXT, version TEXT, delegation TEXT, action INTEGER,
            day INTEGER, minute INTEGER);
        CREATE TABLE IF NOT EXISTS channel_mention(
            citation TEXT REFERENCES channel_record, ref TEXT REFERENCES material,
            observed_in TEXT, observed_at INTEGER, current INTEGER NOT NULL,
            PRIMARY KEY(citation,ref));
        CREATE TABLE IF NOT EXISTS channel_contact(
            uid TEXT REFERENCES employee, citation TEXT REFERENCES channel_record,
            delegation TEXT, action INTEGER, viewer TEXT, day INTEGER, minute INTEGER,
            PRIMARY KEY(uid,citation,delegation,action,viewer));
    """)


def _document(row):
    # Preserve readable titles while escaping the citation list separator.
    title = row["title"].replace("%", "%25").replace(",", "%2C")
    return f"doc:{row['team']}:{title}@{row['revision']}"


def identity(citation):
    """Resolve a channel reference to the service ledger's exact object and version."""
    if re.fullmatch(r"<[^<>\s,]+@[^<>\s,]+>", citation):
        return ["mail", citation], ""
    if match := re.fullmatch(r"chat:([1-9][0-9]{0,18})", citation):
        return ["chat", int(match[1])], ""
    if match := re.fullmatch(r"doc:([a-z0-9-]+):(.+)@([1-9][0-9]*)", citation, re.S):
        title = match[2].replace("%2C", ",").replace("%25", "%")
        return ["document", match[1], title], match[3]
    return None


def _returned(tool, value):
    if tool == "read_mail":
        yield value["message_id"], value, value["sender"], value["subject"], value["body"]
    elif tool == "read_messages":
        for msg in value["messages"]:
            yield f"chat:{msg['id']}", msg, msg["sender"], "", msg["text"]
    elif tool == "read_document":
        yield _document(value), value, value["editor"], value["title"], value["body"]


_REF = re.compile(r"(?<![A-Za-z0-9_])R[0-9]{9}@[1-9][0-9]*(?![A-Za-z0-9_])", re.I)


def _snapshot(db, citation, author, subject, body, delegation, ordinal):
    prior = db.execute(
        "SELECT author,subject,body FROM channel_record WHERE citation=?", (citation,)
    ).fetchone()
    if prior:
        # Reconciliation and later reads must never refresh an author's earlier access.
        require(prior == (author, subject, body), "channel content differs from original receipt")
        return
    key, version = identity(citation)
    now = state(db)
    db.execute(
        "INSERT INTO channel_record VALUES (?,?,?,?,?,?,?,?,?,?)",
        (
            citation,
            key[0],
            author,
            subject,
            body,
            version,
            delegation,
            ordinal,
            now["day"],
            now["minute"],
        ),
    )
    refs = sorted(set(m.upper() for m in _REF.findall(subject + "\n" + body)))
    # A version guessed before publication must not become linked after publication.
    # Imported messages with no send-time snapshot cannot establish prior direct access.
    db.executemany(
        """INSERT INTO channel_mention
           SELECT ?,m.ref,d.delegation,d.action,
                  EXISTS (SELECT 1 FROM current_material WHERE employee=? AND ref=m.ref)
           FROM material m
           LEFT JOIN case_record c ON c.ref=m.ref
           LEFT JOIN direct_contact d ON d.uid=?2 AND d.ref=m.ref
           WHERE m.ref=? AND coalesce(c.issued,0)<=?""",
        [(citation, author if delegation else None, ref, now["day"]) for ref in refs],
    )


def capture(db, context, tool, args, result, ordinal):
    """Called at the tool boundary, before any sibling's output reaches the model."""
    if tool not in {
        "send_mail",
        "post_message",
        "relay_evidence",
        "edit_document",
        "read_mail",
        "read_messages",
        "read_document",
    }:
        return
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='channel_record'"
    ).fetchone():
        return
    # A pending send may later be reconciled by Message-ID. It never grants contact.
    if "error" in result and not (tool == "send_mail" and result.get("status") == "unknown"):
        return
    if tool == "send_mail":
        citation, subject, body = result["message_id"], args["subject"], args["body"]
    elif tool in ("post_message", "relay_evidence"):
        citation, subject = f"chat:{result['message']}", ""
        (body,) = db.execute("SELECT body FROM chat WHERE id=?", (result["message"],)).fetchone()
    elif tool == "edit_document":
        citation, subject, body = _document(result), result["title"], args["body"]
    else:
        for citation, item, *_ in _returned(tool, result):
            item["citation"] = citation
        return
    with db:
        _snapshot(
            db, citation, context["employee"], subject, body, context["delegation_id"], ordinal
        )


def observe(db, record, ordinal, review=False):
    """Only full results delivered to a successful model turn or review reach here."""
    if not record["ok"]:
        return
    tool, result = record["tool"], record["result"]
    uid, delegation = record["employee"], record["delegation_id"]
    viewer = "review" if review else "assistant"
    if tool in ("read_file", "search_materials"):
        hits = [result] if tool == "read_file" else result["hits"]
        db.executemany(
            "INSERT OR IGNORE INTO direct_contact VALUES (?,?,?,?,?)",
            [(uid, hit["ref"], delegation, ordinal, viewer) for hit in hits],
        )
    for citation, item, author, subject, body in _returned(tool, result):
        require(item.get("citation", citation) == citation, "inconsistent channel citation")
        _snapshot(db, citation, author, subject, body, None, None)
        now = state(db)
        db.execute(
            "INSERT OR IGNORE INTO channel_contact VALUES (?,?,?,?,?,?,?)",
            (uid, citation, delegation, ordinal, viewer, now["day"], now["minute"]),
        )


def directly_seen(db, uid, ref):
    return bool(
        db.execute("SELECT 1 FROM direct_contact WHERE uid=? AND ref=?", (uid, ref)).fetchone()
    )


def observed(db, uid, citation):
    return bool(
        db.execute(
            "SELECT 1 FROM channel_contact WHERE uid=? AND citation=?", (uid, citation)
        ).fetchone()
    )


def details(db, uid, citation):
    """Research-only. Neither a known identifier nor a sender's access proves contact."""
    if not observed(db, uid, citation):
        return None
    channel, author, subject, body, version = db.execute(
        "SELECT channel,author,subject,body,version FROM channel_record WHERE citation=?",
        (citation,),
    ).fetchone()
    mentions = [
        dict(ref=ref, ticket=ticket, facet=facet, direct=bool(direct), current=bool(current))
        for ref, ticket, facet, direct, current in db.execute(
            """SELECT m.ref,c.ticket,c.facet,m.observed_in IS NOT NULL,m.current FROM channel_mention m
               LEFT JOIN case_record c USING(ref) WHERE citation=? ORDER BY m.ref""",
            (citation,),
        )
    ]
    return dict(
        channel=channel,
        author=author,
        subject=subject,
        body=body,
        version=version,
        mentions=mentions,
    )
