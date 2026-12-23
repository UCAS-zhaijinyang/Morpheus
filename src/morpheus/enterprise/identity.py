"""Canonical component identities shared by ordinary planning and live publication."""

from functools import lru_cache
from urllib.parse import quote

from .planning import MEDIA


VALID_DAYS = {"minutes": 4, "recap": 4, "handover": 4, "checklist": 5, "directory": 5}
PRIVATE_MEDIA = {"preference", "bookmark"}
SERVICE_MEDIA = {"description", "binding"}


PERSONAL_ACTIONS = {
    "edit_file",
    "assign_task",
    "set_task_status",
    "update_config",
    "grant_access",
    "revoke_access",
    "delete_file",
    "publish_article",
}


def audience(company, user, medium, op):
    if op in PERSONAL_ACTIONS or medium in PRIVATE_MEDIA:
        return "employee", user
    return "project", company.people[user]["project"]


@lru_cache(maxsize=16384)
def _path(*parts):
    return "/".join(quote(part, safe="") for part in parts)


def identity(company, user, medium, op, resource):
    """Name the record. Addressing, subject and revision belong to each edition."""
    if not resource:
        raise ValueError("workspace records require a business resource")
    project = company.people[user]["project"]
    parts = (company.industry, project, medium, resource)
    if medium in PRIVATE_MEDIA:
        return _path(*parts, user)
    if medium in SERVICE_MEDIA:
        # Each registered service has its own definition and argument resolver.
        return _path(*parts, op)
    return _path(*parts)


def entity_kind(medium):
    return {
        "description": "tool",
        "binding": "tool_function",
        "directory": "directory_entry",
    }.get(medium, MEDIA[medium])
