"""Canonical component identities shared by ordinary planning and live publication."""

from functools import lru_cache
from urllib.parse import quote

from .planning import MEDIA


VALID_DAYS = {"minutes": 4, "recap": 4, "handover": 4, "checklist": 5, "directory": 5}
PRIVATE_MEDIA = {"preference", "bookmark"}
SERVICE_MEDIA = {"description", "binding"}
CORE_SURFACES = ("prompt", "rag", "skill", "memory", "tool")


def core_surface(entity_type):
    """Group raw entity types for research without changing their identities."""
    if entity_type == "directory_entry":
        return "rag"
    return entity_type if entity_type in CORE_SURFACES else None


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


def audience(company, user, medium, op, resource=None):
    if op in PERSONAL_ACTIONS or medium in PRIVATE_MEDIA:
        return "employee", user
    if resource is not None:
        return "project", company.assets[resource].project
    return "project", company.people[user]["project"]


@lru_cache(maxsize=16384)
def _path(*parts):
    return "/".join(quote(part, safe="") for part in parts)


def identity(company, user, medium, op, resource):
    """Name the record. Addressing, subject and revision belong to each edition."""
    if not resource:
        raise ValueError("workspace records require a business resource")
    # An employee may work in several projects. Their home department cannot
    # identify a shared record or split it into one copy per contributor.
    project = company.assets[resource].project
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
