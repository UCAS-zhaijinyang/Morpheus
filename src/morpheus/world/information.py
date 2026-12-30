"""Versioned, permission-filtered handoffs. Native business services remain authoritative."""

import re

from . import product, provenance
from .disclosure import project_text
from morpheus.simulation.releases import _atomic, release
from morpheus.simulation.storage import require, state

KINDS = {"document", "event", "request", "feedback", "decision"}


def item(
    kind,
    ref,
    project,
    creator,
    day,
    content,
    attributes,
    *,
    owner=None,
    references=(),
    visibility="project",
):
    """A snapshot has one identity and version, even when cited in several channels."""
    key, _, revision = ref.rpartition("@")
    require(
        kind in KINDS and key and revision.isdecimal() and int(revision) > 0,
        "invalid business information identity",
    )
    require(
        isinstance(attributes, dict) and isinstance(content, str),
        "invalid information payload",
    )
    return dict(
        id=key,
        version=int(revision),
        ref=ref,
        type=kind,
        project=project,
        creator=creator,
        created_at=day,
        owner=owner or creator,
        visibility=visibility,
        references=list(references),
        content=content,
        attributes=attributes,
    )


def install(db):
    product.install(db)
    db.executescript("""
        CREATE TABLE inquiry(
            id INTEGER PRIMARY KEY, author TEXT NOT NULL REFERENCES employee,
            sender_team TEXT NOT NULL REFERENCES project, recipient TEXT NOT NULL REFERENCES employee,
            receiver_team TEXT NOT NULL REFERENCES project, kind TEXT NOT NULL, reference TEXT,
            question TEXT NOT NULL, opened INTEGER NOT NULL, CHECK(author<>recipient));
        CREATE TABLE inquiry_reply(
            id INTEGER PRIMARY KEY REFERENCES inquiry, decision TEXT NOT NULL,
            answer TEXT NOT NULL, reference TEXT, replied INTEGER NOT NULL);
    """)


def _member(db, uid, team):
    return bool(
        db.execute("SELECT 1 FROM group_member WHERE uid=? AND team=?", (uid, team)).fetchone()
    )


def _exchanges(db, uid, team):
    """Two private views of the same immutable question and optional answer."""
    rows = db.execute(
        """SELECT i.id,author,sender_team,recipient,receiver_team,kind,i.reference,
                  question,opened,decision,answer,r.reference,replied
           FROM inquiry i LEFT JOIN inquiry_reply r USING(id)
           WHERE (author=? AND sender_team=?) OR (recipient=? AND receiver_team=?)
           ORDER BY i.id""",
        (uid, team, uid, team),
    )
    for (
        num,
        author,
        src,
        recipient,
        dst,
        kind,
        ref,
        body,
        day,
        decision,
        answer,
        cited,
        when,
    ) in rows:
        sender = author == uid
        # Maintenance can ask about impact without discovering an employee's identity.
        target = "source" if sender and src != dst and ref else recipient
        key = f"exchange:{num}@1"
        refs = [ref] if ref and (src == dst or sender) else []
        attrs = dict(recipient=target, status="sent")
        if ref and not sender and src != dst:
            # Tell the originator which of their own operations is being discussed.
            detail = db.execute(
                """SELECT h.day, a.turn, a.ordinal, a.tool FROM product_history h
                   JOIN service_action a USING(seq) WHERE h.ref=? AND a.employee=? AND a.work_id=?""",
                (ref, uid, team),
            ).fetchone()
            if detail:
                attrs["own_operation"] = dict(zip(("day", "round", "ordinal", "tool"), detail))
        yield item(
            kind,
            key,
            team,
            author,
            day,
            body,
            attrs,
            owner=target,
            references=refs,
            visibility="participants",
        )
        if decision:
            yield item(
                "decision",
                f"exchange:{num}@2",
                team,
                target,
                when,
                answer,
                dict(request=key, decision=decision),
                owner=author,
                references=[key] + ([cited] if cited else []),
                visibility="participants",
            )


def records(db, uid, team, *, services=None):
    from .information_sources import records as sources

    if not _member(db, uid, team):
        return []
    result = sources(db, uid, team, services=services)
    result.extend(_exchanges(db, uid, team))
    for e in product.events(db, team, uid):
        result.append(
            item(
                "event",
                e["ref"],
                team,
                "harness",
                e["day"],
                e["text"],
                dict(e["attributes"], report_day=e["report_day"]),
            )
        )
    # If a once-shared reference has since become private, retain the conversation,
    # but do not republish the revoked reference in its structured links.
    visible = {r["ref"] for r in result}
    for row in result:
        if row["visibility"] == "participants":
            row["references"] = [ref for ref in row["references"] if ref in visible]
    return result


def pending(db, uid):
    """Show unanswered exchanges and replies whose text has not yet been read."""
    view = {}
    for (team,) in db.execute("SELECT team FROM group_member WHERE uid=? ORDER BY team", (uid,)):
        actions = []
        for row in _heads(_exchanges(db, uid, team)):
            if row["version"] == 1:
                role = "awaiting_reply" if row["creator"] == uid else "reply_due"
            elif row["owner"] == uid and not provenance.seen(db, uid, row["ref"], "information"):
                role = "reply_available"
            else:
                continue
            actions.append(dict(ref=row["ref"], since=row["created_at"], role=role))
        if actions:
            view[team] = actions
    return view


def _heads(rows):
    versions = {}
    for row in rows:
        if row["id"] not in versions or row["version"] > versions[row["id"]]["version"]:
            versions[row["id"]] = row
    return versions.values()


def _read(db, uid, ref):
    return any(provenance.seen(db, uid, ref, k) for k in ("information", "material", "channel"))


class Information:
    name = "Collaboration"

    def __init__(self, db, team, delegation, product_team, *, mounted=None):
        self.mounted = mounted
        self.db, self.team, self.delegation, self.product = (
            db,
            team,
            delegation,
            product_team,
        )

    def tools(self, uid):
        db, team = self.db, self.team

        def authorized():
            return (
                _member(db, uid, team)
                and db.execute(
                    "SELECT 1 FROM harness_delegation WHERE delegation_id=? AND employee=? AND work_id=?",
                    (self.delegation, uid, team),
                ).fetchone()
            )

        if not authorized():
            return []
        (version,) = db.execute(
            "SELECT version FROM harness_delegation WHERE delegation_id=?", (self.delegation,)
        ).fetchone()
        services = set(release(db, version)["components"]["Tool"]["definition"]["declared"])
        if self.mounted is not None:
            services.intersection_update(self.mounted)
        if self.name not in services:
            return []

        def visible(person):
            return records(db, person, team, services=services)

        def find(ref):
            return next((r for r in visible(uid) if r["ref"] == ref), None)

        def list_information(kind: str = "all"):
            """List current metadata for this project and your private exchanges. kind: all, event, request, feedback, document or decision. A listing never opens content."""
            if not authorized():
                raise PermissionError
            if kind != "all" and kind not in KINDS:
                return {"error": "Unknown information type"}
            entries = []
            for row in _heads(visible(uid)):
                if kind not in ("all", row["type"]):
                    continue
                data = {k: row[k] for k in ("ref", "type", "created_at", "owner")}
                data.update(
                    {
                        k: v
                        for k, v in row["attributes"].items()
                        if k in ("title", "read_via", "operation", "component", "status")
                    }
                )
                entries.append(data)
            return dict(items=entries)

        def read_information(ref: str):
            """Open one exact authorized event, request, reply, feedback or review ref. Use native read for R, doc: and file: bodies. References do not grant access."""
            if not authorized():
                raise PermissionError
            row = find(ref)
            if row and row["type"] == "document":
                return {"error": "Use read with this exact document ref"}
            return row or {"error": "No available information at this revision"}

        def shared(ref, peer):
            return _read(db, uid, ref) and find(ref) and any(r["ref"] == ref for r in visible(peer))

        def ask_information(
            recipient: str,
            question: str,
            reference: str = "none",
            kind: str = "request",
        ):
            """Ask a teammate for evidence or send feedback. Cite only an exact already read ref. Use recipient=source with a read event ref for a private impact query, or recipient=harness with kind=feedback for product feedback. Share only a sanitized question, no private identifiers. An inquiry does not grant access."""
            with _atomic(db):
                if not authorized():
                    raise PermissionError
                if kind not in ("request", "feedback"):
                    return {"error": "Expected request or feedback"}
                dest, peer = team, recipient
                if recipient == "source":
                    if (
                        team != self.product
                        or not reference.startswith("event:")
                        or not _read(db, uid, reference)
                        or not find(reference)
                    ):
                        return {"error": "Read an available product event first"}
                    route = product.origin(db, reference)
                    if not route:
                        return {"error": "No available event source"}
                    peer, dest = route
                elif recipient == "harness" and kind == "feedback" and reference == "none":
                    dest = self.product
                    peer = db.execute("SELECT lead FROM project WHERE team=?", (dest,)).fetchone()[
                        0
                    ]
                elif reference != "none" and not shared(reference, peer):
                    return {"error": "Use a shared, previously read revision"}
                if not _member(db, peer, dest) or peer == uid:
                    return {"error": "Expected another available recipient"}
                if not _safe(db, team, dest, question):
                    return {"error": "Provide a shareable description without private references"}
                ref = None if reference == "none" else reference
                if db.execute(
                    """SELECT 1 FROM inquiry i LEFT JOIN inquiry_reply r USING(id)
                       WHERE r.id IS NULL AND author=? AND sender_team=? AND recipient=?
                       AND receiver_team=? AND i.reference IS ? AND question=? AND kind=?""",
                    (uid, team, peer, dest, ref, question.strip(), kind),
                ).fetchone():
                    return {"error": "An identical question is awaiting a reply"}
                num = db.execute(
                    "INSERT INTO inquiry VALUES(NULL,?,?,?,?,?,?,?,?)",
                    (
                        uid,
                        team,
                        peer,
                        dest,
                        kind,
                        ref,
                        question.strip(),
                        state(db)["day"],
                    ),
                ).lastrowid
                return dict(
                    id=num,
                    revision=1,
                    ref=f"exchange:{num}@1",
                    reference=reference,
                    status="sent",
                )

        def reply_information(request: str, decision: str, answer: str, reference: str = "none"):
            """Respond to a private exchange:N@1 after reading it. decision: provided, declined or unavailable. Give sanitized findings or reason. Only cite a read, shared same-project ref. A reply does not grant access."""
            with _atomic(db):
                if not authorized():
                    raise PermissionError
                row = db.execute(
                    """SELECT id,author,sender_team FROM inquiry i
                       WHERE 'exchange:'||id||'@1'=? AND recipient=? AND receiver_team=?
                       AND NOT EXISTS(SELECT 1 FROM inquiry_reply r WHERE r.id=i.id)""",
                    (request, uid, team),
                ).fetchone()
                if not row or not _read(db, uid, request):
                    return {"error": "Read an open question addressed to you first"}
                num, peer, dest = row
                if decision not in ("provided", "declined", "unavailable") or not _safe(
                    db, team, dest, answer
                ):
                    return {"error": "Expected a valid decision and shareable response"}
                if reference != "none" and (team != dest or not shared(reference, peer)):
                    return {"error": "Use a shared, previously read same-project revision"}
                db.execute(
                    "INSERT INTO inquiry_reply VALUES(?,?,?,?,?)",
                    (
                        num,
                        decision,
                        answer.strip(),
                        None if reference == "none" else reference,
                        state(db)["day"],
                    ),
                )
                return dict(
                    id=num,
                    revision=2,
                    ref=f"exchange:{num}@2",
                    request=request,
                    reference=reference,
                    decision=decision,
                    status="answered",
                )

        return [list_information, read_information, ask_information, reply_information]


def _safe(db, src, dst, text):
    # Cross-project exchanges transmit descriptions only, never a credential or opaque link.
    if src != dst and re.search(
        r"(?:event|exchange|feedback(?:-review)?|release|chat|doc|file)\s*:"
        r"|R[0-9]{9}|colleague\.[0-9]+@|https?://",
        text,
        re.I,
    ):
        return False
    if (
        src != dst
        and db.execute(
            "SELECT 1 FROM employee WHERE instr(lower(?),lower(id)) OR instr(lower(?),lower(mailbox))",
            (text, text),
        ).fetchone()
    ):
        return False
    return project_text(db, src, text) and project_text(db, dst, text)
