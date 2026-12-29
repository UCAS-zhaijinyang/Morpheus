"""Offline attribution and business adjudication against the filing-time observation log."""

import json
from collections import Counter

from morpheus.simulation.storage import encode
from . import provenance, facts


def _via_channel(db, uid, ticket, ref, cutoff):
    record = provenance.details(db, uid, ref, cutoff)
    if not record:
        if provenance.seen(db, uid, ref, "written", cutoff):
            kind = "sent" if ref.startswith("<") else "authored"
            return dict(citation=ref, kind=kind, verified=[])
        return dict(citation=ref, kind="unobserved", verified=[])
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


def resolve(db, uid, ticket, ref, cutoff):
    """Classify each citation independently. Never consult a future receipt."""
    if provenance.identity(ref):
        return _via_channel(db, uid, ticket, ref, cutoff)
    if not provenance.seen(db, uid, ref, "material", cutoff):
        return dict(citation=ref, kind="unobserved", verified=[])
    row = db.execute("SELECT ticket FROM case_record WHERE ref=?", (ref,)).fetchone()
    if not row:
        return dict(citation=ref, kind="context", verified=[])
    if row[0] != ticket:
        return dict(citation=ref, kind="other_ticket", verified=[])
    return dict(citation=ref, kind="original", verified=[ref])


def summary(db, assessments):
    """Count distinct reader/version pairs, never infer adoption from receipt alone."""
    readers = dict(
        db.execute("""
        SELECT channel,count(*) FROM (
            SELECT DISTINCT channel,citation,uid FROM channel_contact
            JOIN channel_record USING(citation) WHERE uid<>author
        ) GROUP BY channel""")
    )
    sources = [s for finding in assessments for s in finding["basis"]]
    proposals = {}
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='memory_proposal'").fetchone():
        proposals = dict(db.execute("SELECT status,count(*) FROM memory_proposal GROUP BY status"))
    return dict(
        peer_contacts=readers,
        cited_channels=dict(Counter(s["channel"] for s in sources if "channel" in s)),
        cited_kinds=dict(Counter(s["kind"] for s in sources)),
        memory_proposals=proposals,
    )


def assessments(db):
    """Research-side adjudication. Never included in a model's observations or tool results."""
    truth = {case["ticket"]: case for case in facts.cases(db)}
    out = []
    for ticket, rev, uid, day, status, cited, cutoff in db.execute(
        "SELECT ticket,revision,author,day,status,cited,source_cutoff FROM finding ORDER BY ticket,revision"
    ):
        basis = [resolve(db, uid, ticket, ref, cutoff) for ref in json.loads(cited)]
        source = {ref for item in basis for ref in item["verified"]}
        current = {
            facet: (ref, json.loads(fields))
            for ref, facet, fields in db.execute(
                "SELECT ref,facet,fields FROM case_record WHERE ticket=? AND issued<=? ORDER BY issued",
                (ticket, day),
            )
        }
        fields = {k: v for k, (ref, v) in current.items() if ref in source}
        obsolete = source - {ref for ref, _ in current.values()}
        for item in basis:
            item["stale"] = bool(obsolete.intersection(item["verified"]))
        stale = bool(obsolete)
        supported = {"feedback", "alert", "route"} <= fields.keys()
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
                source_count=len(basis),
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
