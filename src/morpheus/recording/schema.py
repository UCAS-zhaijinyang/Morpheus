"""Entity, trace and private state labels for enterprise activity logs."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence


def _sequence(value: Sequence[Any] | str | None) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    return [str(item) for item in value]


def _json_value(value: Any) -> Any:
    """Convert nested dataclass values and tuples into JSON-safe values."""

    if hasattr(value, "to_dict"):
        return value.to_dict()
    if isinstance(value, Mapping):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_value(item) for item in value]
    return value


@dataclass
class EntityTag:
    """Stable identity for an entity touched by a Harness interaction.

    ``EntityTag`` deliberately describes the shared identity surface only.
    Threat labels and trajectory location live in ``StateLabel`` and
    ``TraceTag`` respectively.  This keeps a tool, a retrieved document, a
    memory record, and a business object addressable with the same shape.
    """

    entity_id: str
    entity_type: str
    entity_kind: str | None = None
    operation: str | None = None
    revision: str | int | None = None
    entity_revision: str | int | None = None
    parent_entity_id: str | None = None
    source_entity_ids: list[str] = field(default_factory=list)
    content_ref: str | None = None
    source_entity_id: str | None = None
    attributes: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.entity_id, str) or not self.entity_id.strip():
            raise ValueError("entity_id must be a non-empty string")
        if not isinstance(self.entity_type, str) or not self.entity_type.strip():
            raise ValueError("entity_type must be a non-empty string")
        if self.entity_revision is None:
            self.entity_revision = self.revision
        if self.revision is None:
            self.revision = self.entity_revision
        self.source_entity_ids = _sequence(self.source_entity_ids)
        if self.source_entity_id and self.source_entity_id not in self.source_entity_ids:
            self.source_entity_ids.insert(0, self.source_entity_id)
        if self.source_entity_id is None and self.source_entity_ids:
            self.source_entity_id = self.source_entity_ids[0]
        self.attributes = dict(self.attributes or {})

    def to_dict(self) -> dict[str, Any]:
        return _json_value(self.__dict__)


@dataclass
class TraceTag:
    """Location labels that join an interaction to an employee schedule."""

    trace_id: str | None = None
    event_id: str | None = None
    parent_event_id: str | None = None
    employee_id: str | None = None
    agent_id: str | None = None
    week: str | int | None = None
    date: str | None = None
    sim_time: str | None = None
    schedule_index: str | int | None = None
    activity_trace_id: str | None = None
    source_trace_ids: list[str] = field(default_factory=list)
    interaction_id: str | None = None
    actor_id: str | None = None
    organization_id: str | None = None
    department: str | None = None
    activity_id: str | None = None
    session_id: str | None = None
    call_id: str | None = None
    causal_edge_ids: list[str] = field(default_factory=list)
    schedule_id: str | None = None

    def __post_init__(self) -> None:
        self.source_trace_ids = _sequence(self.source_trace_ids)
        self.causal_edge_ids = _sequence(self.causal_edge_ids)

    def to_dict(self) -> dict[str, Any]:
        payload = _json_value(self.__dict__)
        for key in (
            "interaction_id", "actor_id", "organization_id", "department",
            "activity_id", "session_id", "call_id", "schedule_id",
        ):
            if payload.get(key) is None:
                payload.pop(key, None)
        if not payload.get("causal_edge_ids"):
            payload.pop("causal_edge_ids", None)
        return payload


@dataclass
class StateLabel:
    """Behavior and threat-state labels kept separate from entity identity."""

    behavior: str = "normal"
    threat: str = "none"
    role: str | None = None
    source_kind: str | None = None
    outcome: str | None = None

    def __post_init__(self) -> None:
        if self.behavior not in {"normal", "abnormal", "attack"}:
            raise ValueError("behavior must be normal, abnormal, or attack")
        if self.threat not in {"none", "planted", "triggered", "exposed", "adopted", "executed"}:
            raise ValueError("unsupported threat state")

    def to_dict(self) -> dict[str, Any]:
        return _json_value(self.__dict__)
