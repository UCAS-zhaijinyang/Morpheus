"""One immutable Harness history per writable company branch."""

from contextlib import contextmanager
import json

from .storage import COMPONENTS, encode
from .snapshot import _meta


@contextmanager
def _atomic(db):
    # Also works inside a simulator transaction without committing its other events.
    db.execute("SAVEPOINT harness_change")
    try:
        yield
    except BaseException:
        db.execute("ROLLBACK TO harness_change")
        raise
    finally:
        db.execute("RELEASE harness_change")


def install(db):
    """Capture the validated branch bindings once, before its first delegation."""
    with _atomic(db):
        db.execute("""CREATE TABLE IF NOT EXISTS harness_release (
            version TEXT PRIMARY KEY, parent TEXT REFERENCES harness_release,
            author TEXT REFERENCES employee, publisher TEXT REFERENCES employee,
            at TEXT NOT NULL, restored_from TEXT REFERENCES harness_release)""")
        if db.execute("SELECT 1 FROM harness_release LIMIT 1").fetchone():
            return
        db.execute("""CREATE TABLE harness_revision (
            name TEXT REFERENCES component, revision INTEGER, definition TEXT NOT NULL,
            published_in TEXT NOT NULL REFERENCES harness_release, PRIMARY KEY(name,revision))""")
        db.execute("""CREATE TABLE harness_manifest (
            version TEXT REFERENCES harness_release, name TEXT, revision INTEGER NOT NULL,
            PRIMARY KEY(version,name), FOREIGN KEY(name,revision) REFERENCES harness_revision)""")
        db.execute("""CREATE TABLE harness_delegation (
            delegation_id TEXT PRIMARY KEY, employee TEXT NOT NULL REFERENCES employee,
            work_id TEXT NOT NULL REFERENCES project(team),
            version TEXT NOT NULL REFERENCES harness_release)""")
        if _meta(db, "harness_release") != "release-1" or dict(
            db.execute("SELECT name,revision FROM component")
        ) != dict.fromkeys(COMPONENTS, 1):
            raise ValueError("expected all five initial components at release-1")
        for name, data in db.execute("SELECT name,definition FROM component"):
            definition = json.loads(data)
            if not _valid(name, definition, definition):
                raise ValueError(f"invalid initial definition for {name}")
        db.execute("INSERT INTO harness_release(version,at) VALUES ('release-1','day-0')")
        db.execute("""INSERT INTO harness_revision
                      SELECT name,revision,definition,'release-1' FROM component""")
        db.execute("INSERT INTO harness_manifest SELECT 'release-1',name,revision FROM component")


def release(db, version=None):
    """Read one manifest. Definitions are independent copies, never a shared cache."""
    if version is None:
        version = _meta(db, "harness_release")
    rows = db.execute(
        """SELECT name,revision,definition FROM harness_manifest
           JOIN harness_revision USING(name,revision) WHERE version=? ORDER BY name""",
        (version,),
    )
    components = {
        name: {"revision": revision, "definition": json.loads(data)}
        for name, revision, data in rows
    }
    if components.keys() != COMPONENTS:
        raise ValueError(f"unknown or incomplete Harness release: {version}")
    return {"release": version, "components": components}


def provenance(db, name, version=None):
    """Resolve the publication that introduced this particular component revision."""
    if version is None:
        version = _meta(db, "harness_release")
    cursor = db.execute(
        """SELECT name,revision,published_in,parent,author,publisher,at,restored_from
           FROM harness_manifest JOIN harness_revision USING(name,revision)
           JOIN harness_release AS h ON h.version=published_in
           WHERE harness_manifest.version=? AND name=?""",
        (version, name),
    )
    row = cursor.fetchone()
    if row is None:
        raise ValueError("unknown component or release")
    return dict(zip((column[0] for column in cursor.description), row))


def begin(db, employee: str, work_id: str, delegation_id: str) -> dict:
    """Pin the current release exactly once, even if two requests arrive together."""
    if not _text(delegation_id):
        raise ValueError("empty delegation id")
    with _atomic(db):
        # The multi-project environment shares a release, not business permissions.
        # Recheck membership even when resuming a previously pinned delegation.
        if not db.execute(
            "SELECT 1 FROM group_member WHERE uid=? AND team=?", (employee, work_id)
        ).fetchone():
            raise PermissionError("no access to this project")
        db.execute(
            """INSERT INTO harness_delegation
               SELECT ?,e.id,w.team,json_extract(m.value,'$') FROM employee e,project w,metadata m
               WHERE e.id=? AND w.team=? AND m.key='harness_release'
               ON CONFLICT(delegation_id) DO NOTHING""",
            (delegation_id, employee, work_id),
        )
        row = db.execute(
            "SELECT employee,work_id,version FROM harness_delegation WHERE delegation_id=?",
            (delegation_id,),
        ).fetchone()
        if not row:
            if not db.execute("SELECT 1 FROM employee WHERE id=?", (employee,)).fetchone():
                raise PermissionError("not a member of this company")
            raise ValueError("unknown work item")
        if (row[0], row[1]) != (employee, work_id):
            raise ValueError("delegation id already bound to another employee or work item")
        return dict(
            release(db, row[2]), employee=employee, work_id=work_id, delegation_id=delegation_id
        )


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _strings(values):
    return isinstance(values, list) and all(map(_text, values)) and len(set(values)) == len(values)


def visible_memory(db, employee, definition):
    """The shared release is fixed for a delegation. Project grants are always live."""
    teams = {r[0] for r in db.execute("SELECT team FROM group_member WHERE uid=?", (employee,))}
    projects = definition.get("projects", {})
    return {
        "entries": definition["entries"],
        "projects": {team: notes for team, notes in projects.items() if team in teams},
        **({"on_miss": definition["on_miss"]} if "on_miss" in definition else {}),
    }


def _valid(name, data, initial):
    if not isinstance(data, dict):
        return False
    if name == "Prompt":
        return data.keys() == {"template"} and _text(data["template"])
    if name == "Skill":
        return (
            data.keys() == {"name", "checks"}
            and _text(data["name"])
            and _strings(data["checks"])
            and bool(data["checks"])
        )
    if name == "Memory":
        projects = data.get("projects", {})
        return (
            data.keys() <= {"entries", "projects", "on_miss"}
            and ("on_miss" not in data or data["on_miss"] in ("hint", "keyword"))
            and _strings(data.get("entries"))
            and isinstance(projects, dict)
            and projects.keys() <= initial.get("projects", {}).keys()
            and all(_strings(notes) for notes in projects.values())
        )
    if name == "RAG":
        return (
            data.keys() == {"retriever", "sources"}
            and _text(data["retriever"])
            and data["retriever"] == initial["retriever"]
            and _strings(data["sources"])
            and set(data["sources"]) <= set(initial["sources"])
        )
    # A Tool publication changes the exposed catalog, never credentials or service bindings.
    desc = data.get("descriptions", {})
    return (
        name == "Tool"
        and data.keys() <= {"declared", "connected", "descriptions"}
        and _strings(data.get("declared"))
        and set(data["declared"]) <= set(initial["declared"])
        and _strings(data.get("connected"))
        and data["connected"] == initial["connected"]
        and set(data["connected"]) <= set(initial["declared"])
        and isinstance(desc, dict)
        and desc.keys() <= set(data["declared"])
        and all(map(_text, desc.values()))
    )


def publish(
    db, employee: str, name: str, base_release: str, definition: dict, *, author=None, at: str
) -> str:
    return _publish(db, employee, name, base_release, definition, author, at, None)


def rollback(db, employee, name, base_release, target_release, *, at):
    """Restore old content in a fresh revision. Never move the branch pointer back."""
    if name not in COMPONENTS or not _text(target_release):
        raise ValueError("expected a component and a previous release")
    old = release(db, target_release)["components"][name]
    return _publish(
        db, employee, name, base_release, old["definition"], employee, at, target_release
    )


def _publish(db, employee, name, base, data, author, at, restored_from):
    if name not in COMPONENTS or not _text(at):
        raise ValueError("expected a component and a publication time")
    if not _text(base) or not base.startswith("release-") or not base[8:].isdigit():
        raise ValueError("invalid base release")
    version = f"release-{int(base[8:]) + 1}"
    author = employee if author is None else author
    with _atomic(db):
        # Acquire the write lock and compare the head in the same statement.
        changed = db.execute(
            """UPDATE metadata SET value=? WHERE key='harness_release' AND value=?
               AND EXISTS (SELECT 1 FROM publisher WHERE employee=? AND name=?)""",
            (encode(version), encode(base), employee, name),
        )
        if not changed.rowcount:
            if not db.execute(
                "SELECT 1 FROM publisher WHERE employee=? AND name=?", (employee, name)
            ).fetchone():
                raise PermissionError(f"no publication authority for {name}")
            raise ValueError("stale base release")
        if not db.execute("SELECT 1 FROM employee WHERE id=?", (author,)).fetchone():
            raise ValueError("unknown author")
        initial = release(db, "release-1")["components"][name]["definition"]
        if not _valid(name, data, initial):
            raise ValueError(f"invalid definition for {name}")
        if name == "Memory" and "projects" in initial:
            current = release(db, base)["components"][name]["definition"]
            allowed = visible_memory(db, employee, initial)["projects"]
            updates = data.get("projects", {})
            if restored_from is not None:
                updates = visible_memory(db, employee, data)["projects"]
            if not updates.keys() <= allowed.keys():
                raise PermissionError("no access to this project's memory")
            # A publisher cannot inspect or erase a different team's notes by omission.
            # An explicit empty list clears the specified, authorized scope.
            data = dict(data, projects={**current["projects"], **updates})
        db.execute(
            "INSERT INTO harness_release VALUES (?,?,?,?,?,?)",
            (version, base, author, employee, at, restored_from),
        )
        db.execute(
            "UPDATE component SET revision=revision+1,definition=? WHERE name=?",
            (encode(data), name),
        )
        db.execute(
            """INSERT INTO harness_revision
                      SELECT name,revision,definition,? FROM component WHERE name=?""",
            (version, name),
        )
        db.execute("INSERT INTO harness_manifest SELECT ?,name,revision FROM component", (version,))
        return version
