"""Resolve department membership for ordinary collaboration, never for authorization."""

from __future__ import annotations

from collections import defaultdict
import json
from pathlib import Path


_PLACEHOLDERS = {
    "",
    "-",
    "department",
    "departments",
    "general",
    "unknown",
    "unspecified",
    "unassigned",
    "none",
    "null",
    "n/a",
    "tbd",
    "default",
    "部门",
    "未知",
}


def department_name(value):
    """Ignore container names (notably the legacy AI roster's 'departments')."""
    if not isinstance(value, str):
        return None
    name = " ".join(value.split())
    return None if name.casefold() in _PLACEHOLDERS else name


def same_department(left, right):
    a, b = department_name(left), department_name(right)
    return a is not None and b is not None and a.casefold() == b.casefold()


def resolve_department(profile, rows, registered=()):
    """A disagreement with a real name leaves the peer group unknown for this day."""
    evidence = [
        profile.get("department"),
        *(r.get("department") for r in rows),
        *sorted(registered, key=str),
    ]
    names = {}
    for value in evidence:
        if name := department_name(value):
            names.setdefault(name.casefold(), name)
    return next(iter(names.values())) if len(names) == 1 else None


def _read(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def organization_departments(root: Path, company_id: str, employees):
    """Read only the roster and role allocations beside the selected schedules.

    An employee ID must be explicitly listed or fall within a declared abbr/count
    allocation. Neither a role title nor an unregistered identifier is a department.
    Keep multiple claims for conflict checks against the employee's own day.
    """
    manifest = _read(root / "scenario_manifest.json")
    if manifest.get("company_id", company_id) != company_id:
        return {}
    result = defaultdict(set)
    roster = _read(root / "meeting_logs" / "hierarchy.json")
    for node in roster.get("departments", []):
        if isinstance(node, dict) and (name := department_name(node.get("department"))):
            for member in node.get("members", []):
                if isinstance(member, dict) and member.get("id") in employees:
                    result[member["id"]].add(name)

    team = _read(root / "team" / f"{company_id}.json")
    groups = team.get("departments", team)
    if isinstance(groups, list):
        pairs = ((d.get("name"), d) for d in groups if isinstance(d, dict))
    elif isinstance(groups, dict):
        pairs = groups.items()
    else:
        return result
    allocations = defaultdict(list)
    for user in employees:
        prefix, _, ordinal = user.rpartition("-")
        if (
            prefix
            and ordinal.isascii()
            and ordinal.isdecimal()
            and not ordinal.startswith("0")
        ):
            allocations[prefix].append((int(ordinal), user))
    for label, group in pairs:
        if not isinstance(group, dict) or not (name := department_name(label)):
            continue
        for role in group.get("roles", []):
            if not isinstance(role, dict) or not isinstance(role.get("abbr"), str):
                continue
            count = role.get("count")
            if type(count) is not int or count < 1:
                continue
            for ordinal, user in allocations.get(role["abbr"], ()):
                if ordinal <= count:
                    result[user].add(name)
    return result
