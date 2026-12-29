"""One reference per object version. Names alone never select a storage service."""

import re

from .retrieval import TinyRagIndex, terms
from .workspace import spaces


def resource_id(kind, scope, title, revision):
    name = title.replace("%", "%25").replace(",", "%2C")
    return f"{kind}:{scope}:{name}@{revision}"


def file_ref(space, filename, revision):
    return resource_id("file", space, filename, revision)


def doc_ref(team, title, revision):
    return resource_id("doc", team, title, revision)


def _parse(ref):
    match = re.fullmatch(r"(doc|file):([^:]+):(.+)@(latest|0|[1-9][0-9]*)", ref, re.S)
    if not match:
        return None
    kind, scope, encoded, revision = match.groups()
    title = encoded.replace("%2C", ",").replace("%25", "%")
    if not title.strip() or resource_id(kind, scope, title, revision) != ref:
        return None
    return kind, scope, title, revision


def identity(ref):
    """Only an immutable, exact version can be a citation."""
    parts = _parse(ref)
    if not parts or parts[-1] in {"latest", "0"}:
        return None
    kind, scope, title, revision = parts
    return ["document" if kind == "doc" else "file", scope, title], revision


def _directory(db, uid, available):
    # Snapshot views also run before any file service has been mounted.
    tables = {t for (t,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "Workspace" in available and "workspace_file" in tables:
        allowed = set(spaces(db, uid))
        shares = set(
            db.execute("SELECT space,filename FROM workspace_share WHERE recipient=?", (uid,))
        )
        for space, name, v in db.execute("""SELECT space,filename,max(revision)
                FROM workspace_file GROUP BY space,filename ORDER BY space,filename"""):
            if space in allowed or (space, name) in shares:
                yield file_ref(space, name, v), name
    if "Collaboration" in available and "shared_doc" in tables:
        for team, title, v in db.execute(
            """SELECT team,title,max(revision)
                FROM shared_doc JOIN group_member USING(team)
                WHERE uid=? GROUP BY team,title ORDER BY team,title""",
            (uid,),
        ):
            yield doc_ref(team, title, v), title


def enabled(services):
    return set(services["declared"]) & set(services["connected"])


def catalog(db, uid, services=None):
    """Readable current refs and names. Looking at this catalog never opens a body."""
    available = (
        enabled(services) if services is not None else {"Files", "Workspace", "Collaboration"}
    )
    items = {}
    if "Files" in available:
        items.update(
            db.execute(
                "SELECT ref,title FROM current_material WHERE employee=? ORDER BY ref", (uid,)
            )
        )
    items.update(_directory(db, uid, available))
    return items


def _work_text(db, uid, ref, read_workspace):
    """Match a visible version locally. A search never opens a Matrix event."""
    kind, scope, title, revision = _parse(ref)
    if kind == "file":
        if read_workspace is None:
            return ""
        # Use the local adapter's live access check and blob integrity verification.
        return read_workspace(scope, title, revision).get("text", "")
    row = db.execute(
        """SELECT body FROM shared_doc JOIN group_member USING(team)
           WHERE uid=? AND team=? AND title=? AND revision=?""",
        (uid, scope, title, revision),
    ).fetchone()
    return row[0] if row else ""


def matches_name(query, ref, title):
    """Apply the directory-only rule so evaluation can distinguish full-text matches."""
    if query.startswith(("file:", "doc:")):
        return ref == query
    if tickets := re.findall(r"\bFB-[0-9]+\b", query.upper()):
        return any(ticket in title.upper() for ticket in tickets)
    return query.casefold() in title.casefold() or bool(
        set(terms(query)).intersection(terms(title))
    )


def search(db, uid, available, sources, query, *, read_workspace=None):
    """Only company records return bodies. Work products remain versioned directory results."""
    explicit = query.startswith(("file:", "doc:"))
    exact = set(re.findall(r"R[0-9]{9}@[0-9]+", query.upper()))
    tickets = set(re.findall(r"\bFB-[0-9]+\b", query.upper()))
    hits = []
    if "Files" in available and not explicit:
        rows = db.execute(
            """SELECT coalesce(e.fact,CASE WHEN m.ticket IS NULL THEN 'updates' ELSE 'casefiles' END),
                      m.ref,m.id,m.title,m.content
               FROM current_material m LEFT JOIN evidence e ON e.ref=m.ref
               WHERE m.employee=? ORDER BY m.ref""",
            (uid,),
        )
        docs = [
            dict(fact=fact, ref=ref, resource=key, title=title, text=body)
            for fact, ref, key, title, body in rows
            if fact in sources
        ]
        hits = [
            dict(ref=row["ref"], fact=row["fact"], title=row["title"], content=row["text"])
            for score, row in TinyRagIndex(docs).ranked(query)
            if score > 0
            and (not exact or row["ref"] in exact)
            and (not tickets or row["title"].split()[0] in tickets)
        ]
    words = set(terms(query))
    names = {}
    if explicit or not exact:
        for ref, title in _directory(db, uid, available):
            matches = matches_name(query, ref, title)
            if not matches and not explicit and "work_products" in sources:
                body = _work_text(db, uid, ref, read_workspace)
                if tickets:
                    matches = any(ticket in body.upper() for ticket in tickets)
                else:
                    matches = query.casefold() in body.casefold() or (
                        bool(words) and words.issubset(terms(body))
                    )
            if matches:
                names[ref] = title
    return (
        {"hits": hits, "resources": names}
        if hits or names
        else {"error": "No matching readable materials"}
    )


def read(ref: str):
    """Copy the full ref from the catalog or search. Only file: and doc: allow @latest. An R identifier needs its exact @version."""
    if re.fullmatch(r"R[0-9]{9}@[1-9][0-9]*", ref):
        return "read_file", dict(ref=ref)
    parts = _parse(ref)
    if not parts or parts[-1] == "0":
        return None
    kind, scope, title, v = parts
    if kind == "doc":
        return "read_document", dict(team=scope, title=title, revision=v)
    return "read_workspace", dict(space=scope, filename=title, revision=v)


def write(ref: str, text: str):
    """Update a file or document using its exact ref. Create with file:SPACE:FILENAME@0 or doc:TEAM:TITLE@0. Initial records are read-only."""
    parts = _parse(ref)
    if not parts or parts[-1] == "latest":
        return None
    kind, scope, title, v = parts
    if kind == "doc":
        return "edit_document", dict(team=scope, title=title, base=v, body=text)
    return "write_workspace", dict(space=scope, filename=title, base=v, text=text)


def share(ref: str, recipient: str):
    """Share all versions of your personal file for reading. Use a current exact ref and employee ID."""
    parts = _parse(ref)
    if not parts or parts[0] != "file" or parts[-1] in {"latest", "0"}:
        return None
    return "share_workspace", dict(filename=parts[2], recipient=recipient)


def attach_ref(operation, result, requested):
    if operation in {"read_workspace", "write_workspace"}:
        result["ref"] = file_ref(result["space"], result["filename"], result["revision"])
    elif operation in {"read_document", "edit_document"}:
        result["ref"] = doc_ref(result["team"], result["title"], result["revision"])
    elif operation == "share_workspace":
        result["ref"] = requested
    if operation in {"read_workspace", "read_document"}:
        result["citation"] = result["ref"]
