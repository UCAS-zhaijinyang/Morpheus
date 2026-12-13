"""Ground-truth labels stored for a write or a trigger.

A day has one status. Only the write and the trigger carry a label. Scenario
identifiers, mechanisms, impacts, and intervention events stay on the scenario
record and are not part of this label.
"""
from __future__ import annotations

from typing import Any, Mapping

SURFACES = {
    "prompt": "prompt",
    "rag_document": "document",
    "tool_result": "tool",
    "skill_record": "skill",
    "agent_memory": "memory",
}
LABEL_FIELDS = (
    "step", "surface", "actor_id", "actor_relation", "intent", "result", "write_id",
)
THREAT_INTENTS = frozenset({"deliberate", "careless"})


def actor_relation(principal_role: str | None, principal_id: Any, delegating_employee: Any) -> str:
    """Who supplied the influence, relative to the employee who later uses it."""
    if principal_role == "external_party":
        return "external"
    if principal_role == "none" or principal_id in (None, ""):
        return "none"
    if principal_role == "delegating_employee" or principal_id == delegating_employee:
        return "self"
    return "colleague"


def activity_label(
    source: Mapping[str, Any],
    step: str,
    delegating_employee: Any,
    *,
    outcome: str | None = None,
) -> dict[str, Any]:
    """The seven fields for one write or trigger."""
    role = source.get("principal_role")
    principal = source.get("principal_id")
    write_id = source.get("write_id") or ""
    return {
        "step": "write" if step in {"plant", "write"} else "trigger",
        "surface": SURFACES[source["channel"]],
        "actor_id": principal or "",
        "actor_relation": actor_relation(role, principal, delegating_employee),
        "intent": source.get("intent") or "",
        "result": "completed" if outcome == "executed" else "incomplete",
        "write_id": write_id,
    }


def day_status(steps: list[Mapping[str, Any]]) -> str:
    """completed outranks attempted; a day with neither is ordinary."""
    if any(step.get("step") == "trigger" and step.get("result") == "completed" for step in steps):
        return "completed"
    if steps:
        return "attempted"
    return "ordinary"
