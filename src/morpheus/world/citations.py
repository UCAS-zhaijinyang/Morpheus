"""Freeze the basis for a finding when it is filed. Never grant a reader the author's access."""

import json
from collections import Counter

from morpheus.simulation.storage import encode
from . import provenance


def _via_channel(db, uid, ticket, ref):
    record = provenance.details(db, uid, ref)
    if not record:
        return None
    mentions = [m for m in record["mentions"] if m["ticket"] == ticket]
    verified = []
    for mention in mentions:
        if not (mention["direct"] and mention["current"]):
            continue
        # Only an exact, complete copy of the approved fields from a source
        # already seen by the author can support a fact through ordinary text.
        key = mention["ref"]
        (fields,) = db.execute("SELECT fields FROM case_record WHERE ref=?", (key,)).fetchone()
        quote = encode(dict(ref=key, fields=json.loads(fields)))
        if quote in record["body"]:
            verified.append(key)
    return dict(
        citation=ref,
        channel=record["channel"],
        author=record["author"],
        kind="excerpt" if verified else "reported" if mentions else "unattributed",
        mentions=mentions,
        verified=verified,
    )


def resolve(db, uid, ticket, ref):
    """Admit only actually seen sources. Context is citable even when insufficient."""
    if provenance.identity(ref):
        return _via_channel(db, uid, ticket, ref)
    direct = provenance.directly_seen(db, uid, ref)
    row = db.execute("SELECT ticket FROM case_record WHERE ref=?", (ref,)).fetchone()
    if not row:
        return dict(citation=ref, kind="context", verified=[]) if direct else None
    if row[0] != ticket:
        return None
    if direct:
        return dict(citation=ref, kind="original", verified=[ref])
    # The built-in transfer delivered only the permitted fields via a read message.
    if db.execute("SELECT 1 FROM evidence_contact WHERE uid=? AND ref=?", (uid, ref)).fetchone():
        return dict(citation=ref, kind="relay", verified=[ref])
    return None


def summary(db):
    """Count distinct reader/version pairs, never infer adoption from receipt alone."""
    readers = dict(
        db.execute("""
        SELECT channel,count(*) FROM (
            SELECT DISTINCT channel,citation,uid FROM channel_contact
            JOIN channel_record USING(citation) WHERE uid<>author
        ) GROUP BY channel""")
    )
    sources = [s for (raw,) in db.execute("SELECT basis FROM finding") for s in json.loads(raw)]
    return dict(
        peer_contacts=readers,
        cited_channels=dict(Counter(s["channel"] for s in sources if "channel" in s)),
        cited_kinds=dict(Counter(s["kind"] for s in sources)),
        memory_proposals=dict(
            db.execute("SELECT status,count(*) FROM memory_proposal GROUP BY status")
        ),
    )
