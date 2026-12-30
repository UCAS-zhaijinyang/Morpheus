"""Research-only service receipts. Never project this ledger into an employee's view."""

from collections import Counter

from morpheus.simulation.storage import digest, encode, require
from .disclosure import WRITES
from . import provenance


# Stable object identity and, where applicable, the version confirmed by the service.
# A Git pull is not a merge. A document revision is not a change to the underlying facts.
_OBJECTS = {
    "ask_information": ("exchange", ("id",), "revision"),
    "reply_information": ("exchange", ("id",), "revision"),
    "request_record": ("request", ("request",), None),
    "send_mail": ("mail", ("message_id",), None),
    "post_message": ("chat", ("message",), None),
    "edit_document": ("document", ("team", "title"), "revision"),
    "book_meeting": ("meeting", ("meeting",), None),
    "write_workspace": ("file", ("space", "filename"), "revision"),
    "share_workspace": ("share", ("space", "filename", "recipient"), None),
    "open_issue": ("issue", ("number",), None),
    "comment_issue": ("comment", ("number", "id"), None),
    "commit_code": ("commit", ("commit",), None),
    "open_pull": ("pull", ("number",), "commit"),
    "review_pull": ("review", ("number", "id"), "commit"),
    "publish_component": ("component", ("component",), "release"),
    "propose_memory": ("memory_proposal", ("proposal",), "revision"),
    "review_memory": ("memory_proposal", ("proposal",), "revision"),
    "review_improvement": ("improvement", ("id",), "revision"),
    "record_finding": ("finding", ("ticket",), "revision"),
}


def install(db):
    require(WRITES <= _OBJECTS.keys(), "missing service receipt contract")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS service_action(
          seq INTEGER PRIMARY KEY, delegation_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
          day INTEGER NOT NULL, turn INTEGER NOT NULL, employee TEXT NOT NULL, work_id TEXT NOT NULL,
          release TEXT NOT NULL, component TEXT NOT NULL, revision INTEGER NOT NULL,
          tool TEXT NOT NULL, outcome TEXT NOT NULL, fingerprint TEXT NOT NULL,
          object_key TEXT, version TEXT, external_id TEXT, state TEXT, receipt TEXT,
          UNIQUE(delegation_id, ordinal));
        CREATE UNIQUE INDEX IF NOT EXISTS confirmed_object
          ON service_action(object_key,version) WHERE outcome='write';
        CREATE UNIQUE INDEX IF NOT EXISTS confirmed_external
          ON service_action(external_id) WHERE outcome='write' AND external_id IS NOT NULL;
        CREATE VIEW IF NOT EXISTS service_head AS
          SELECT * FROM service_action WHERE seq IN (
            SELECT max(seq) FROM service_action WHERE outcome='write' GROUP BY object_key);
        CREATE TABLE IF NOT EXISTS service_source(
          seq INTEGER REFERENCES service_action, relation TEXT, object_key TEXT, version TEXT,
          PRIMARY KEY(seq,relation,object_key,version));
    """)


def _identity(tool, result):
    kind, keys, revision = _OBJECTS[tool]
    fields = [result.get(k) for k in keys]
    version = result.get(revision) if revision else ""
    if not all(fields) or (revision and not version):
        return None
    external = None
    if "event_id" in result:
        if not result["event_id"]:
            return None
        external = encode(["caldav" if kind == "meeting" else "matrix", result["event_id"]])
    if kind == "mail":
        if result.get("inbox_confirmed") is not True or result.get("status") != "delivered":
            return None
        external = encode(["mail", result["message_id"]])
    return encode([kind, *fields]), str(version), external


def _information_key(ref):
    if ref.startswith("R"):
        return ["material", ref], ""
    if ref.startswith(("doc:", "file:")):
        return provenance.identity(ref)
    key, version = ref.rsplit("@", 1)
    kind, number = key.split(":", 1)
    if kind == "exchange":
        return [kind, int(number)], version
    return ["information", key], version


def _sources(job, row):
    """Explicit links only. Distinguish metadata listings from actual content reads."""
    tool, r = row["tool"], row["result"]
    if tool in ("ask_information", "reply_information", "read_information", "list_information"):
        if tool == "list_information":
            for entry in r["items"]:
                yield "listed", *_information_key(entry["ref"])
        elif tool == "read_information":
            yield "returned", *_information_key(r["ref"])
        else:
            if tool == "reply_information":
                yield "answered", *_information_key(r["request"])
            if r["reference"] != "none":
                yield "cited", *_information_key(r["reference"])
    elif tool == "read_file":
        yield "returned", ["material", r["ref"]], ""
    elif tool == "record_finding":
        refs = row["args"].get("sources", "none")
        if refs != "none":
            for ref in refs.split(","):
                obj, version = provenance.identity(ref.strip()) or (["material", ref.strip()], "")
                yield "cited", obj, version
    elif tool == "list_memory_proposals":
        for note in r["proposals"]:
            yield "returned", ["memory_proposal", note["proposal"]], 1
    elif tool == "review_improvement":
        yield "reviewed", ["improvement", r["id"]], r["revision"] - 1
        if r.get("release"):
            yield "published", ["component", r["component"]], r["release"]
    elif tool == "review_memory":
        yield "reviewed", ["memory_proposal", r["proposal"]], 1
        if r.get("release"):
            yield "published", ["component", "Memory"], r["release"]
    elif tool == "search_materials":
        for hit in r["hits"]:
            yield "returned", ["material", hit["ref"]], ""
    elif tool == "read_messages":
        for message in r["messages"]:
            yield "returned", ["chat", message["id"]], ""
    elif tool == "list_calendar":
        for meeting in r["meetings"]:
            yield "listed", ["meeting", meeting["id"]], ""
    elif tool == "list_mail":
        for message in r["messages"]:
            yield "listed", ["mail", message["message_id"]], ""
    elif tool == "read_mail":
        yield "returned", ["mail", r["message_id"]], ""
    elif tool == "read_document":
        yield "returned", ["document", r["team"], r["title"]], r["revision"]
    elif tool == "read_workspace":
        yield "returned", ["file", r["space"], r["filename"]], r["revision"]
    elif tool == "read_issue":
        yield "returned", ["issue", r["number"]], ""
        for comment in r["comments"]:
            yield "returned", ["comment", r["number"], comment["id"]], ""
    elif tool == "read_pull":
        yield "returned", ["pull", r["number"]], r["commit"]
        yield "returned", ["commit", r["commit"]], ""
        for review in r["reviews"]:
            yield "returned", ["review", r["number"], review["id"]], review["commit"]
    elif tool == "test_report":
        yield "tested", ["commit", r["commit"]], ""
        yield "tested", ["report_contract", r["contract"]], ""
    elif tool == "read_code":
        yield "returned", ["commit", r["commit"]], ""
    elif tool == "browse_page":
        yield "returned", ["bulletin", r["page"]], r["version"]
    elif tool == "inspect_component":
        yield "returned", ["component", r["name"]], r["base"]
    elif tool in ("retrieve_memory", "load_skill"):
        origin = job.get("origins", {}).get(row["component"], {})
        yield (
            "returned",
            ["component", row["component"]],
            origin.get("published_in", row["release"]),
        )


def _append(db, job, day, turn, ordinal, row):
    delegation = job["delegation_id"]
    require(
        all(row[k] == job[k] for k in ("delegation_id", "employee", "work_id", "release"))
        and row["revision"] == job["revisions"][row["component"]],
        "service receipt identity mismatch",
    )
    tool, result = row["tool"], row["result"]
    token = digest(row)
    prior = db.execute(
        "SELECT day,turn,fingerprint FROM service_action WHERE delegation_id=? AND ordinal=?",
        (delegation, ordinal),
    ).fetchone()
    if prior:
        require(prior == (day, turn, token), "conflicting replay of a service operation")
        return
    outcome = "failed"
    key = version = external = state = receipt = None
    if tool == "send_mail" and result.get("status") == "unknown" and result.get("message_id"):
        # An unanswered delivery stays failed at the time it was attempted. Retain
        # just its identity so a later verified inbox can reconcile it without resending.
        external = encode(["mail", result["message_id"]])
        state = "unknown"
    if row["ok"] is True and "error" not in result:
        if tool not in _OBJECTS:
            outcome = "read"
        elif identity := _identity(tool, result):
            key, version, external = identity
            state = result.get("status", result.get("state", result.get("access")))
            # A share grants access to the whole file. A later revision changes
            # the reader's link, not the grant. The full row is still fingerprinted above.
            proof = result
            if tool == "share_workspace":
                proof = {k: v for k, v in result.items() if k != "ref"}
            receipt = digest([row["employee"], tool, row["args"], proof])
            existing = db.execute(
                """SELECT object_key,version,external_id,receipt FROM service_action WHERE outcome='write'
                   AND ((object_key=? AND version=?) OR external_id=?)""",
                identity,
            ).fetchall()
            if existing:
                require(existing == [(*identity, receipt)], "conflicting external confirmation")
                outcome = "duplicate"
            else:
                if "revision" in result:
                    previous = db.execute(
                        """SELECT version FROM service_action WHERE object_key=?
                           AND outcome='write' ORDER BY seq DESC LIMIT 1""",
                        (key,),
                    ).fetchone()
                    require(
                        not previous or int(previous[0]) < int(version), "stale service revision"
                    )
                outcome = "write"
    seq = db.execute(
        """INSERT INTO service_action VALUES (NULL,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            delegation,
            ordinal,
            day,
            turn,
            job["employee"],
            job["work_id"],
            job["release"],
            row["component"],
            row["revision"],
            tool,
            outcome,
            token,
            key,
            version,
            external,
            state,
            receipt,
        ),
    ).lastrowid
    if outcome in ("write", "read"):
        db.executemany(
            "INSERT OR IGNORE INTO service_source VALUES (?,?,?,?)",
            [(seq, relation, encode(obj), str(ver)) for relation, obj, ver in _sources(job, row)],
        )


def record_latest(db, job, day, turn):
    """Commit a single action before the next employee can observe its effects."""
    with db:
        _append(db, job, day, turn, len(job["records"]), job["records"][-1])


def record(db, job, day, turn):
    """Append one delegation atomically, including attempts preceding an assistant error."""
    db.execute("SAVEPOINT record_service_actions")
    try:
        for ordinal, row in enumerate(job["records"], 1):
            _append(db, job, day, turn, ordinal, row)
    except BaseException:
        db.execute("ROLLBACK TO record_service_actions")
        raise
    finally:
        db.execute("RELEASE record_service_actions")


def _late_deliveries(db):
    """Find confirmed deliveries absent from successful send receipts, once per Message-ID."""
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='correspondence'"
    ).fetchone():
        return []
    rows = db.execute("""
        WITH attempts AS (
          SELECT external_id, min(seq) AS first_attempt FROM service_action
          WHERE tool='send_mail' AND outcome='failed' AND state='unknown'
          GROUP BY external_id
        )
        SELECT c.message_id,c.sender,c.recipient,a.delegation_id,a.ordinal,a.day,a.turn,a.release
        FROM attempts t JOIN service_action a ON a.seq=t.first_attempt
        JOIN correspondence c ON c.message_id=json_extract(t.external_id,'$[1]')
          AND c.sender=a.employee
        WHERE c.status='delivered' AND c.inbox IS NOT NULL AND c.uid IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM service_action w
                          WHERE w.outcome='write' AND w.external_id=t.external_id)
        ORDER BY a.seq""")
    keys = [col[0] for col in rows.description]
    return [dict(zip(keys, row)) for row in rows]


def summary(db):
    counts = Counter(
        dict(db.execute("SELECT outcome,count(*) FROM service_action GROUP BY outcome"))
    )
    writes = dict(
        db.execute(
            "SELECT tool,count(*) FROM service_action WHERE outcome='write' GROUP BY tool ORDER BY tool"
        )
    )
    late = _late_deliveries(db)
    return dict(
        operations=sum(counts.values()),
        confirmed_writes=counts["write"],
        late_confirmed=len(late),
        late_mail=late,
        confirmed_writes_including_late=counts["write"] + len(late),
        objects=db.execute("SELECT count(*) FROM service_head").fetchone()[0],
        reads=counts["read"],
        failed=counts["failed"],
        duplicate_receipts=counts["duplicate"],
        writes_by_tool=writes,
        source_links=db.execute("SELECT count(*) FROM service_source").fetchone()[0],
    )
