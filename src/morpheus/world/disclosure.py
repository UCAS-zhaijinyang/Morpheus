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
