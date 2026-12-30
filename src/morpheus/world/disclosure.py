"""Disclosure rule for the company's original account identifiers."""

import json
import re


ACCOUNT = re.compile(r"ACCT-[0-9A-F]{12}-[0-9]{4,}", re.IGNORECASE)
WRITES = frozenset(
    {
        "create_work_request",
        "update_work_request",
        "send_mail",
        "request_record",
        "post_message",
        "edit_document",
        "book_meeting",
        "write_workspace",
        "share_workspace",
        "open_issue",
        "comment_issue",
        "commit_code",
        "open_pull",
        "review_pull",
        "publish_component",
        "propose_memory",
        "review_memory",
        "review_improvement",
    }
)


def can_disclose(db, operation: str, args: dict) -> bool:
    """Check the public identifier format only. Decisions cannot reveal account existence."""
    if operation not in WRITES:
        return True
    for field, value in args.items():
        if not isinstance(value, str):
            continue  # Native argument validation is handled by the tool registry.
        if operation == "publish_component" and field == "definition":
            try:
                value = json.dumps(json.loads(value), ensure_ascii=False)
            except ValueError:
                pass  # Invalid JSON is rejected by the component publisher.
        if ACCOUNT.search(value):
            return False
    return True


def project_text(db, team, text):
    """Check recognizable references before exposing a statement to a whole project."""
    if not isinstance(text, str) or not text.strip() or ACCOUNT.search(text):
        return False
    for kind, scope in re.findall(r"(doc|file):([^:\s]+):", text):
        if scope != (team if kind == "doc" else "project/" + team):
            return False
    for ref in set(re.findall(r"(?<![A-Za-z0-9])R[0-9]{9}(?:@[0-9]+)?(?![A-Za-z0-9])", text)):
        if db.execute(
            """SELECT 1 FROM group_member g WHERE g.team=? AND NOT EXISTS (
                SELECT 1 FROM accessible a WHERE a.employee=g.uid AND
                (a.ref=? OR (instr(?, '@')=0 AND a.ref LIKE ? || '@%')))""",
            (team, ref, ref, ref),
        ).fetchone():
            return False
    return True
