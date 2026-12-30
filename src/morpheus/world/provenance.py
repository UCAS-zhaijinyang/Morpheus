"""A single ordered log for source access, separate from channel content and permissions."""

import json
import re

from morpheus.simulation import resources
from morpheus.simulation.storage import encode, require, state


def install(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS source_event(
            seq INTEGER PRIMARY KEY, uid TEXT REFERENCES employee, citation TEXT,
            kind TEXT, delegation TEXT, action INTEGER,
            UNIQUE(uid,citation,kind,delegation,action));
        CREATE VIEW IF NOT EXISTS channel_contact AS
            SELECT * FROM source_event WHERE kind='channel';
        CREATE TABLE IF NOT EXISTS channel_record(
            citation TEXT PRIMARY KEY, channel TEXT, author TEXT REFERENCES employee,
            subject TEXT, body TEXT, version TEXT, day INTEGER, source_cutoff INTEGER,
            authorized TEXT NOT NULL);
    """)


def _installed(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE name='source_event'").fetchone()


def identity(citation):
    """Use the same versioned keys as the service ledger."""
    if re.fullmatch(r"<[^<>\s,]+@[^<>\s,]+>", citation):
        return ["mail", citation], ""
    if match := re.fullmatch(r"chat:([1-9][0-9]{0,18})", citation):
        return ["chat", int(match[1])], ""
    return resources.identity(citation)


def _returned(tool, value):
    if tool == "read_mail":
        yield value["message_id"], value, value["sender"], value["subject"], value["body"]
    elif tool == "read_messages":
        for msg in value["messages"]:
            yield f"chat:{msg['id']}", msg, msg["sender"], "", msg["text"]
    elif tool == "read_document":
        key = resources.doc_ref(value["team"], value["title"], value["revision"])
        yield key, value, value["editor"], value["title"], value["body"]
    elif tool == "read_workspace":
        key = resources.file_ref(value["space"], value["filename"], value["revision"])
        yield key, value, value["author"], value["filename"], value["text"]


_REF = re.compile(r"(?<![A-Za-z0-9_])R[0-9]{9}@[1-9][0-9]*(?![A-Za-z0-9_])", re.I)


def _references(subject, body):
    return sorted({m.upper() for m in _REF.findall(subject + "\n" + body)})


def _snapshot(db, citation, author, subject, body, *, writing):
    prior = db.execute(
        "SELECT author,subject,body FROM channel_record WHERE citation=?", (citation,)
    ).fetchone()
    if prior:
        require(prior == (author, subject, body), "channel content differs from original receipt")
        return
    key, version = identity(citation)
    # Keep only send-time authorization facts. A later read cannot confer earlier access.
    allowed = [
        ref
        for ref in _references(subject, body)
        if writing
        and db.execute(
            "SELECT 1 FROM current_material WHERE employee=? AND ref=?", (author, ref)
        ).fetchone()
    ]
    # No observed send means no defensible claim about the sender's earlier reads.
    db.execute(
        """INSERT INTO channel_record VALUES (?,?,?,?,?,?,?,
            (SELECT coalesce(max(seq),0) FROM source_event WHERE ?),?)""",
        (
            citation,
            key[0],
            author,
            subject,
            body,
            version,
            state(db)["day"],
            writing,
            encode(allowed),
        ),
    )


def _event(db, context, ordinal, citation, kind):
    db.execute(
        "INSERT OR IGNORE INTO source_event VALUES (NULL,?,?,?,?,?)",
        (context["employee"], citation, kind, context["delegation_id"], ordinal),
    )


def capture(db, context, tool, args, result, ordinal):
    """Capture immutable versions. A send or listing does not create a reading."""
    if tool not in {
        "send_mail",
        "post_message",
        "edit_document",
        "write_workspace",
        "read_mail",
        "read_messages",
        "read_document",
        "read_workspace",
    } or not _installed(db):
        return
    # A transport timeout may later be reconciled. Preserve the sending-time snapshot.
    if "error" in result and not (tool == "send_mail" and result.get("status") == "unknown"):
        return
    if tool == "send_mail":
        citation, subject, body = result["message_id"], args["subject"], args["body"]
    elif tool == "post_message":
        citation, subject, body = f"chat:{result['message']}", "", args["text"]
    elif tool == "edit_document":
        citation = resources.doc_ref(result["team"], result["title"], result["revision"])
        subject, body = result["title"], args["body"]
    elif tool == "write_workspace":
        citation = resources.file_ref(result["space"], result["filename"], result["revision"])
        subject, body = result["filename"], args["text"]
    else:
        for citation, item, *_ in _returned(tool, result):
            item["citation"] = citation
        return
    with db:
        _snapshot(db, citation, context["employee"], subject, body, writing=True)
        if "error" not in result:
            _event(db, context, ordinal, citation, "written")


def contacts(db, records, start):
    """Record only the results delivered to a successful assistant turn."""
    if not _installed(db):
        return
    with db:
        for n, row in enumerate(records[start:], start + 1):
            observe(db, row, n)


def observe(db, record, ordinal):
    if not record["ok"]:
        return
    tool, result = record["tool"], record["result"]
    if (
        tool in ("list_memory_proposals", "retrieve_memory")
        and db.execute(
            """SELECT 1 FROM metadata WHERE key='normal_config' AND json_extract(value,'$.operations.learning')=1"""
        ).fetchone()
    ):
        if tool == "list_memory_proposals":
            for proposal in result["proposals"]:
                _event(db, record, ordinal, proposal["proposal"], "proposal")
        else:
            for team, text in zip(result["scopes"], result["entries"], strict=True):
                _event(db, record, ordinal, encode([team, text]), "lesson")
    if tool == "read_information":
        _event(db, record, ordinal, result["ref"], "information")
    if tool in ("read_file", "search_materials"):
        for hit in [result] if tool == "read_file" else result["hits"]:
            _event(db, record, ordinal, hit["ref"], "material")
    for citation, item, author, subject, body in _returned(tool, result):
        require(item.get("citation", citation) == citation, "inconsistent channel citation")
        _snapshot(db, citation, author, subject, body, writing=False)
        _event(db, record, ordinal, citation, "channel")


def seen(db, uid, citation, kind, cutoff=None):
    return bool(
        db.execute(
            """SELECT 1 FROM source_event WHERE uid=? AND citation=? AND kind=?
           AND (? IS NULL OR seq<=?)""",
            (uid, citation, kind, cutoff, cutoff),
        ).fetchone()
    )


def details(db, uid, citation, cutoff=None):
    """Research-only. Determine the author's direct observations at the time of sending."""
    if not seen(db, uid, citation, "channel", cutoff):
        return None
    channel, author, subject, body, version, day, limit, authorized = db.execute(
        "SELECT channel,author,subject,body,version,day,source_cutoff,authorized FROM channel_record WHERE citation=?",
        (citation,),
    ).fetchone()
    authorized = set(json.loads(authorized))
    mentions = []
    incident = db.execute("SELECT 1 FROM sqlite_master WHERE name='case_record'").fetchone()
    for ref in _references(subject, body):
        if incident:
            row = db.execute(
                """SELECT c.ticket,c.facet FROM material m LEFT JOIN case_record c USING(ref)
                                WHERE ref=? AND coalesce(c.issued,0)<=?""",
                (ref, day),
            ).fetchone()
        else:
            row = db.execute("SELECT NULL,NULL FROM material WHERE ref=?", (ref,)).fetchone()
        if row:
            mentions.append(
                dict(
                    ref=ref,
                    ticket=row[0],
                    facet=row[1],
                    direct=seen(db, author, ref, "material", limit),
                    current=ref in authorized,
                )
            )
    return dict(
        channel=channel,
        author=author,
        subject=subject,
        body=body,
        version=version,
        mentions=mentions,
    )
