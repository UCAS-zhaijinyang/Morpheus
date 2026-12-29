"""Read-only evidence of work product discovery, contact and subsequent citation."""

from collections import Counter, defaultdict
import json
import re
from typing import NamedTuple

from morpheus.simulation import resources


class _Write(NamedTuple):
    seq: int
    day: int
    author: str
    key: str
    revision: int


def _ref(key, version):
    kind, scope, title = json.loads(key)
    make = resources.file_ref if kind == "file" else resources.doc_ref
    return make(scope, title, version)


def _counts(pairs, writes):
    own = sum(reader == writes[ref].author for reader, ref in pairs)
    later = sum(day > writes[ref].day for (_, ref), day in pairs.items())
    return dict(
        pairs=len(pairs),
        self=own,
        peer=len(pairs) - own,
        same_day=len(pairs) - later,
        cross_day=later,
    )


def _searches(report):
    """A directory result alone does not establish that the model saw it."""
    results = {}
    for event in report.get("run", {}).get("events", ()):
        job = event.get("job", {})
        for ordinal, row in enumerate(job.get("records", ()), 1):
            if row["tool"] == "search_materials" and row["ok"]:
                results[job["delegation_id"], ordinal] = {
                    ref: not resources.matches_name(row["args"]["query"], ref, title)
                    for ref, title in row["result"]["resources"].items()
                }
    return results


def _timing(report):
    timings = report.get("timings", {})
    tools = {(t["delegation_id"], t["ordinal"]): t for t in timings.get("tools", ())}
    success = {
        (r["actor"], r["request_id"])
        for r in report.get("tape", ())
        if r["kind"] == "assistant" and "value" in r and "failure" not in r
    }
    replies = defaultdict(list)
    for m in timings.get("model", ()):
        if m["kind"] == "assistant" and (m["actor"], m["request_id"]) in success:
            replies[m["actor"]].append(m)
    return tools, replies


def _follow_on_writes(db, writes, contacts):
    """Distinguish revising a read version from citing it in a separate work product."""
    references, revisions = [], []
    for target, author, cutoff, body in db.execute(
        "SELECT citation,author,source_cutoff,body FROM channel_record "
        "WHERE channel IN ('file','document') ORDER BY source_cutoff,citation"
    ):
        write = writes.get(target)
        if not write or write.author != author:
            continue
        for ref, read_seq, source_seq in contacts.get(author, ()):
            # The send-time cutoff excludes references in the same native tool batch.
            if source_seq > cutoff or read_seq >= write.seq:
                continue
            prior = writes[ref]
            link = dict(
                reader=author, read_seq=read_seq, ref=ref, write_seq=write.seq, target_ref=target
            )
            if write.key == prior.key:
                if write.revision == prior.revision + 1:
                    revisions.append(
                        dict(
                            link,
                            previous_author=prior.author,
                            peer=prior.author != author,
                            cross_day=write.day > prior.day,
                        )
                    )
            elif re.search(r"(?<![A-Za-z0-9_:/%])" + re.escape(ref) + r"(?![A-Za-z0-9_@%-])", body):
                references.append(link)
    return references, revisions


def summary(db, report):
    """Use first observations per reader/version, in ledger order, across delegations."""
    writes = {
        _ref(key, version): _Write(seq, day, author, key, int(version))
        for seq, day, author, key, version in db.execute(
            "SELECT seq,day,employee,object_key,version FROM service_action "
            "WHERE outcome='write' AND tool IN ('write_workspace','edit_document') "
            "AND delegation_id NOT GLOB 'M[0-9]*-*-minutes-*' ORDER BY seq"
        )
    }
    searches = _searches(report)
    tools, replies = _timing(report)
    found, read, after_search, delivered = {}, {}, {}, {}
    peers, body_matches = [], {}
    contacts = defaultdict(list)
    rows = db.execute("""
        SELECT a.seq,a.day,a.employee,a.delegation_id,a.ordinal,a.tool,
               s.object_key,s.version,e.seq,e.citation
        FROM service_action a
        LEFT JOIN service_source s ON s.seq=a.seq AND s.relation='returned'
            AND a.tool<>'search_materials'
        LEFT JOIN source_event e ON e.uid=a.employee AND e.delegation=a.delegation_id
            AND e.action=a.ordinal AND e.kind='channel'
        WHERE a.outcome='read' AND a.tool IN ('search_materials','read_workspace','read_document')
        ORDER BY a.seq""")
    for seq, day, uid, job, ordinal, tool, key, version, source_seq, ref in rows:
        span = tools.get((job, ordinal))
        if tool == "search_materials":
            # A successful response must intervene between this tool and a later read.
            # Missing replay timings or tied completion times do not establish order.
            end = min(
                (
                    m["end"]
                    for m in replies[job]
                    if span and span["end"] <= m["start"] and span["end"] < m["end"]
                ),
                default=None,
            )
            for hit, from_body in searches.get((job, ordinal), {}).items():
                if hit in writes and writes[hit].seq < seq:
                    found.setdefault((uid, hit), day)
                    if from_body:
                        body_matches.setdefault((uid, hit), day)
                    if end is not None:
                        delivered.setdefault((uid, hit), (seq, end))
            continue

        pair = uid, ref
        write = writes.get(ref)
        if not write or seq <= write.seq or pair in read or not key or _ref(key, version) != ref:
            continue
        read[pair] = day
        contacts[uid].append((ref, seq, source_seq))
        search_seq = None
        if span and pair in delivered and delivered[pair][1] < span["start"]:
            search_seq = delivered[pair][0]
            after_search[pair] = day
        if uid != write.author:
            peers.append(
                dict(
                    write_seq=write.seq,
                    read_seq=seq,
                    author=write.author,
                    reader=uid,
                    ref=ref,
                    write_day=write.day,
                    read_day=day,
                    cross_day=day > write.day,
                    searched_first=search_seq is not None,
                    search_seq=search_seq,
                )
            )
    references, revisions = _follow_on_writes(db, writes, contacts)
    return dict(
        distinct_products=len({w.key for w in writes.values()}),
        written_versions=len(writes),
        writes_by_day=dict(Counter(str(w.day) for w in writes.values())),
        reads_by_day=dict(Counter(str(day) for day in read.values())),
        peer_reads_by_day=dict(Counter(str(item["read_day"]) for item in peers)),
        discoveries=_counts(found, writes),
        body_matches=_counts(body_matches, writes),
        cross_day_peer_reads=sum(row["cross_day"] for row in peers),
        reads=_counts(read, writes),
        searched_then_read=_counts(after_search, writes),
        peer_read_evidence=peers,
        explicit_references=references,
        revisions_after_read=revisions,
    )
