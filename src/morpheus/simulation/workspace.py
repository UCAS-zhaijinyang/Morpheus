"""Versioned employee, department and project file spaces beneath a per-run root."""

from hashlib import sha256
from pathlib import Path
import re


class Workspace:
    name = "Workspace"

    def __init__(self, db, root):
        self.db, self.root = db, Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        db.executescript("""
            CREATE TABLE IF NOT EXISTS workspace_file(space TEXT,filename TEXT, revision INTEGER,
              author TEXT,sha TEXT,PRIMARY KEY(space,filename,revision));
            CREATE TABLE IF NOT EXISTS workspace_share(space TEXT,filename TEXT,recipient TEXT,
              PRIMARY KEY(space,filename,recipient));
        """)

    def spaces(self, uid):
        dept = self.db.execute("SELECT department FROM employee WHERE id=?", (uid,)).fetchone()
        if not dept:
            return []
        return ["personal/" + uid, "department/" + dept[0]] + [
            "project/" + r[0]
            for r in self.db.execute(
                "SELECT team FROM group_member WHERE uid=? ORDER BY team", (uid,)
            )
        ]

    def tools(self, uid):
        db = self.db

        def check(space, filename, write=False):
            if not re.fullmatch(r"[\w.-]{1,100}", filename) or filename in (".", ".."):
                return False
            return space in self.spaces(uid) or (
                not write
                and db.execute(
                    "SELECT 1 FROM workspace_share WHERE space=? AND filename=? AND recipient=?",
                    (space, filename, uid),
                ).fetchone()
                is not None
            )

        def write_workspace(space: str, filename: str, base: str, text: str):
            """Create or revise one file. Supply a personal, department or project space and the current base revision (0 to create)."""
            if not check(space, filename, True):
                return {"error": "No write access or invalid filename"}
            raw = text.encode()
            sha = sha256(raw).hexdigest()
            with db:
                row = db.execute(
                    """INSERT INTO workspace_file
                    SELECT ?,?,coalesce(max(revision),0)+1,?,? FROM workspace_file
                    WHERE space=? AND filename=? HAVING CAST(coalesce(max(revision),0) AS TEXT)=?
                    RETURNING revision""",
                    (space, filename, uid, sha, space, filename, base),
                ).fetchone()
                if not row:
                    return {"error": "Stale file base"}
                # Logical names never become host paths. Shared blobs are immutable.
                target = self.root / sha
                try:
                    with target.open("xb") as stream:
                        stream.write(raw)
                except FileExistsError:
                    if target.is_symlink() or target.read_bytes() != raw:
                        raise ValueError("workspace content conflict")
            return dict(space=space, filename=filename, revision=row[0], author=uid, sha=sha)

        def read_workspace(space: str, filename: str, revision: str):
            """Read an authorized file by exact revision or latest."""
            if not check(space, filename):
                return {"error": "No read access"}
            row = db.execute(
                """SELECT revision,author,sha FROM workspace_file WHERE space=? AND filename=?
                AND (cast(revision AS TEXT)=? OR ?='latest') ORDER BY revision DESC LIMIT 1""",
                (space, filename, revision, revision),
            ).fetchone()
            if not row:
                return {"error": "Missing file version"}
            v, author, sha = row
            path = self.root / sha
            if not re.fullmatch("[0-9a-f]{64}", sha) or path.is_symlink() or not path.is_file():
                return {"error": "No valid stored file"}
            raw = path.read_bytes()
            if sha256(raw).hexdigest() != sha:
                return {"error": "File integrity mismatch"}
            return dict(
                space=space,
                filename=filename,
                revision=v,
                author=author,
                sha=sha,
                text=raw.decode(),
            )

        def share_workspace(filename: str, recipient: str):
            """Give a colleague read access to all versions of one of your personal files."""
            space = "personal/" + uid
            if (
                not db.execute("SELECT 1 FROM employee WHERE id=?", (recipient,)).fetchone()
                or not db.execute(
                    "SELECT 1 FROM workspace_file WHERE space=? AND filename=?", (space, filename)
                ).fetchone()
            ):
                return {"error": "Missing file or employee"}
            with db:
                db.execute(
                    "INSERT OR IGNORE INTO workspace_share VALUES (?,?,?)",
                    (space, filename, recipient),
                )
            return dict(space=space, filename=filename, recipient=recipient, access="read")

        return [write_workspace, read_workspace, share_workspace]
