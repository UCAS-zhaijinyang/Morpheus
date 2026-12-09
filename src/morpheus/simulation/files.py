"""File operations for one employee, run as bash inside that employee's directory.

The command is a real shell, limited to file work. Its writes are the file
modality: path and body, not a work-card field.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3] / "var" / "employee_files"
_FILE_WORDS = (
    "document", "documentation", "file", "webpage", "web page", "report",
    "article", "checklist", "spreadsheet", "calendar", "script", "source code",
    "intranet", "shared drive", "repository", "readme", "publish",
)
_FORBIDDEN = re.compile(
    r"\.\./|`|\$\(|\b(sudo|curl|wget|ssh|nc|python|pip|rm|chmod|chown|kill|mkfs|dd)\b|(^|[\s;|&])/",
)


def workspace_root() -> Path:
    override = (os.environ.get("MORPHEUS_FILE_ROOT") or "").strip()
    return Path(override) if override else _ROOT


def workspace(employee_id: str) -> Path:
    path = (workspace_root() / employee_id).resolve()
    path.mkdir(parents=True, exist_ok=True)
    return path


def activity_writes_file(activity: str) -> bool:
    """The scheduled work names a document or page the employee would write."""
    text = (activity or "").lower()
    if any(token in text for token in ("browse", "loaf around", "industry news")) and not any(
        token in text for token in ("document", "file", "report", "article", "page")
    ):
        return False
    return any(token in text for token in _FILE_WORDS)


def file_command(activity: str, trace_id: str) -> str:
    """One bash write whose body is this activity's own text."""
    slug = re.sub(r"[^a-z0-9]+", "-", (activity or "note").lower()).strip("-")[:48] or "note"
    name = f"{slug}-{trace_id[:8]}.txt"
    body = (activity or "").strip().replace("EOF_MORPHEUS", "END")
    body = body.replace("$(", "(").replace("`", "'").replace("../", "/")
    return f"mkdir -p notes && cat > notes/{name} <<'EOF_MORPHEUS'\n{body}\nEOF_MORPHEUS\n"


def run_bash(employee_id: str, command: str) -> dict:
    """Run one file command in the employee directory and return the files it changed."""
    text = (command or "").strip()
    root = workspace(employee_id)
    if not text or _FORBIDDEN.search(text):
        return {
            "status": "error",
            "error_type": "invalid_tool_request",
            "tool": "bash",
            "message": "bash is limited to file operations inside the employee directory",
            "files": [],
        }
    before = _snapshot(root)
    try:
        completed = subprocess.run(
            ["bash", "-c", text],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=15,
            env={"PATH": "/usr/bin:/bin", "HOME": str(root)},
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {
            "status": "error",
            "error_type": "invalid_tool_request",
            "tool": "bash",
            "message": "bash timed out",
            "files": [],
        }
    files = _changed(root, before)
    return {
        "status": "ok" if completed.returncode == 0 else "error",
        "exit_code": completed.returncode,
        "stdout": completed.stdout[-4000:],
        "stderr": completed.stderr[-2000:],
        "files": files,
    }


def _snapshot(root: Path) -> dict[str, int]:
    found = {}
    for path in root.rglob("*"):
        if path.is_file():
            found[str(path.relative_to(root))] = path.stat().st_mtime_ns
    return found


def _changed(root: Path, before: dict[str, int]) -> list[dict[str, str]]:
    rows = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        relative = str(path.relative_to(root))
        if before.get(relative) == path.stat().st_mtime_ns:
            continue
        rows.append({
            "path": relative,
            "content": path.read_text(encoding="utf-8", errors="replace")[:4000],
        })
    return rows
