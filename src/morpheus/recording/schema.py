"""Canonical, JSON-serializable events for Morpheus trajectories.

The simulator has several existing audit sinks.  ``TrajectoryContext`` carries
the stable causal metadata shared by those sinks, while ``EventEnvelope``
records one observable transition.  The schema is deliberately permissive so
existing schedule and Harness records can be migrated incrementally without
discarding their original fields.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
import threading
from typing import Any, Mapping, Sequence
import uuid


_TRAJECTORY_LOCK = threading.Lock()


def _identifier(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex}"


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
        # Keep the original compact shape for legacy callers.  Extended
        # coordinates are emitted whenever a producer supplies them.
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


@dataclass
class TrajectoryContext:
    """Causal metadata shared by events belonging to one task trace."""

    trace_id: str = field(default_factory=lambda: _identifier("trace"))
    employee_id: str | None = None
    agent_id: str | None = None
    actor_id: str | None = None
    week: str | int | None = None
    date: str | None = None
    sim_time: str | None = None
    schedule_index: str | int | None = None
    activity_trace_id: str | None = None
    scenario_id: str | None = None
    attack_id: str | None = None
    attack_stage: str | int | None = None
    threat_phase: str | None = None
    organization_id: str | None = None
    project_id: str | None = None
    department: str | None = None
    department_head: str | None = None
    planning_protocol: str | None = None
    purpose: str | None = None
    task_purpose: str | None = None
    intent_id: str = field(default_factory=lambda: _identifier("intent"))
    human_principal: str | None = None
    human_intent: dict[str, Any] = field(default_factory=dict)
    agent_intent: dict[str, Any] = field(default_factory=dict)
    initiator_agent_id: str | None = None
    caller_agent_id: str | None = None
    executor_agent_id: str | None = None
    runtime_id: str | None = None
    session_id: str | None = None
    interaction_id: str | None = None
    handoff_id: str | None = None
    execution_mode: str | None = None
    delegation_scope: dict[str, Any] = field(default_factory=dict)
    approval_scope: dict[str, Any] = field(default_factory=dict)
    approval_id: str | None = None
    approval_expiry: str | None = None
    source_ids: list[str] = field(default_factory=list)
    resource_ids: list[str] = field(default_factory=list)
    recipient: list[str] = field(default_factory=list)
    entity_tags: list[EntityTag | Mapping[str, Any]] = field(default_factory=list)
    trace_tag: TraceTag | Mapping[str, Any] = field(default_factory=TraceTag)
    state_label: StateLabel | Mapping[str, Any] = field(default_factory=StateLabel)
    source_provenance: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.source_ids = _sequence(self.source_ids)
        self.resource_ids = _sequence(self.resource_ids)
        self.recipient = _sequence(self.recipient)
        self.entity_tags = [
            tag if isinstance(tag, EntityTag) else EntityTag(**tag)
            for tag in (self.entity_tags or [])
            if tag is not None
        ]
        self.trace_tag = (
            self.trace_tag if isinstance(self.trace_tag, TraceTag)
            else TraceTag(**(self.trace_tag or {}))
        )
        self.state_label = (
            self.state_label if isinstance(self.state_label, StateLabel)
            else StateLabel(**(self.state_label or {}))
        )
        self.human_intent = dict(self.human_intent or {})
        self.agent_intent = dict(self.agent_intent or {})
        self.delegation_scope = dict(self.delegation_scope or {})
        self.approval_scope = dict(self.approval_scope or {})
        self.source_provenance = dict(self.source_provenance or {})
        self.metadata = dict(self.metadata or {})

    @classmethod
    def from_dict(cls, value: Mapping[str, Any] | None) -> "TrajectoryContext":
        """Build a context from an existing audit record."""

        if not value:
            return cls()
        fields = {field_name for field_name in cls.__dataclass_fields__}
        return cls(**{key: value[key] for key in fields if key in value})

    def to_dict(self) -> dict[str, Any]:
        return _json_value(self.__dict__)


@dataclass
class EventEnvelope:
    """One observable event in a provenance-bearing trajectory."""

    event_type: str
    trace_id: str
    event_id: str = field(default_factory=lambda: _identifier("event"))
    parent_event_id: str | None = None
    employee_id: str | None = None
    week: str | int | None = None
    date: str | None = None
    sim_time: str | None = None
    schedule_index: str | int | None = None
    activity_trace_id: str | None = None
    # Canonical interaction identity.  The legacy fields below remain in the
    # envelope so old readers can continue to consume the same JSONL records.
    entity_id: str | None = None
    entity_type: str | None = None
    entity_kind: str | None = None
    entity_revision: str | int | None = None
    parent_entity_id: str | None = None
    source_entity_ids: list[str] = field(default_factory=list)
    content_ref: str | None = None
    interaction_id: str | None = None
    actor_id: str | None = None
    agent_id: str | None = None
    behavior_state: str | None = None
    threat_state: str | None = None
    source_kind: str | None = None
    common_tags: list[str] = field(default_factory=list)
    specific_tags: list[str] = field(default_factory=list)
    status_tags: list[str] = field(default_factory=list)
    correlation_id: str | None = None
    task_id: str | None = None
    recorded_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    scenario_id: str | None = None
    attack_id: str | None = None
    attack_stage: str | int | None = None
    threat_phase: str | None = None
    label: str | None = None

    organization_id: str | None = None
    project_id: str | None = None
    department: str | None = None
    department_head: str | None = None
    planning_protocol: str | None = None
    purpose: str | None = None
    task_purpose: str | None = None
    intent_id: str | None = None

    human_principal: str | None = None
    human_intent: dict[str, Any] = field(default_factory=dict)
    agent_intent: dict[str, Any] = field(default_factory=dict)
    initiator_agent_id: str | None = None
    caller_agent_id: str | None = None
    executor_agent_id: str | None = None
    runtime_id: str | None = None
    session_id: str | None = None
    handoff_id: str | None = None
    execution_mode: str | None = None

    delegation_scope: dict[str, Any] = field(default_factory=dict)
    approval_scope: dict[str, Any] = field(default_factory=dict)
    approval_id: str | None = None
    approval_expiry: str | None = None
    source_ids: list[str] = field(default_factory=list)
    resource_ids: list[str] = field(default_factory=list)
    operation: str | None = None
    recipient: list[str] = field(default_factory=list)
    entity_tags: list[EntityTag | Mapping[str, Any]] = field(default_factory=list)
    trace_tag: TraceTag | Mapping[str, Any] = field(default_factory=TraceTag)
    state_label: StateLabel | Mapping[str, Any] = field(default_factory=StateLabel)
    source_provenance: dict[str, Any] = field(default_factory=dict)

    tool_name: str | None = None
    tool_call: dict[str, Any] = field(default_factory=dict)
    tool_result: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.source_ids = _sequence(self.source_ids)
        self.resource_ids = _sequence(self.resource_ids)
        self.recipient = _sequence(self.recipient)
        self.source_entity_ids = _sequence(self.source_entity_ids)
        self.common_tags = _sequence(self.common_tags)
        self.specific_tags = _sequence(self.specific_tags)
        self.status_tags = _sequence(self.status_tags)
        self.entity_tags = [
            tag if isinstance(tag, EntityTag) else EntityTag(**tag)
            for tag in (self.entity_tags or [])
            if tag is not None
        ]
        self.trace_tag = (
            self.trace_tag if isinstance(self.trace_tag, TraceTag)
            else TraceTag(**(self.trace_tag or {}))
        )
        self.state_label = (
            self.state_label if isinstance(self.state_label, StateLabel)
            else StateLabel(**(self.state_label or {}))
        )
        if self.entity_tags:
            primary = self.entity_tags[0]
            self.entity_id = self.entity_id or primary.entity_id
            self.entity_type = self.entity_type or primary.entity_type
            self.entity_kind = self.entity_kind or primary.entity_kind
            self.entity_revision = self.entity_revision or primary.entity_revision
            self.parent_entity_id = self.parent_entity_id or primary.parent_entity_id
            if not self.source_entity_ids:
                self.source_entity_ids = list(primary.source_entity_ids)
            self.content_ref = self.content_ref or primary.content_ref
        self.behavior_state = self.behavior_state or self.state_label.behavior
        self.threat_state = self.threat_state or self.state_label.threat
        self.source_kind = self.source_kind or self.state_label.source_kind
        self.trace_tag = TraceTag(
            trace_id=self.trace_tag.trace_id or self.trace_id,
            event_id=self.trace_tag.event_id or self.event_id,
            parent_event_id=self.trace_tag.parent_event_id or self.parent_event_id,
            employee_id=self.trace_tag.employee_id or self.employee_id,
            agent_id=self.trace_tag.agent_id or self.executor_agent_id,
            week=self.trace_tag.week if self.trace_tag.week is not None else self.week,
            date=self.trace_tag.date or self.date,
            sim_time=self.trace_tag.sim_time or self.sim_time,
            schedule_index=(
                self.trace_tag.schedule_index
                if self.trace_tag.schedule_index is not None
                else self.schedule_index
            ),
            activity_trace_id=self.trace_tag.activity_trace_id or self.activity_trace_id,
            source_trace_ids=self.trace_tag.source_trace_ids,
            interaction_id=self.trace_tag.interaction_id or self.interaction_id,
            actor_id=self.trace_tag.actor_id or self.actor_id,
            organization_id=self.trace_tag.organization_id or self.organization_id,
            department=self.trace_tag.department or self.department,
            activity_id=self.trace_tag.activity_id,
            session_id=self.trace_tag.session_id or self.session_id,
            call_id=self.trace_tag.call_id or self.tool_call.get("call_id"),
            causal_edge_ids=self.trace_tag.causal_edge_ids,
            schedule_id=self.trace_tag.schedule_id,
        )
        for field_name in (
            "human_intent",
            "agent_intent",
            "delegation_scope",
            "approval_scope",
            "tool_call",
            "tool_result",
            "source_provenance",
            "metadata",
        ):
            setattr(self, field_name, dict(getattr(self, field_name) or {}))

    @classmethod
    def from_context(
        cls,
        event_type: str,
        context: TrajectoryContext | Mapping[str, Any] | None = None,
        **fields: Any,
    ) -> "EventEnvelope":
        """Create an event while copying all shared context fields."""

        context_value = (
            context
            if isinstance(context, TrajectoryContext)
            else TrajectoryContext.from_dict(context)
        )
        values = context_value.to_dict()
        values.update(fields)
        values["event_type"] = event_type
        values.setdefault("trace_id", context_value.trace_id)
        return cls(**values)

    def to_dict(self) -> dict[str, Any]:
        """Return a stable JSON-ready representation with all schema fields."""

        return _json_value(self.__dict__)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, default=str)


def new_context(**fields: Any) -> TrajectoryContext:
    """Create a trace context with a fresh trace ID unless one is supplied."""

    return TrajectoryContext(**fields)


def new_event(
    event_type: str,
    context: TrajectoryContext | Mapping[str, Any] | None = None,
    **fields: Any,
) -> dict[str, Any]:
    """Create a JSON-ready event dictionary for an audit sink."""

    return EventEnvelope.from_context(event_type, context, **fields).to_dict()


def append_trajectory_event(log_dir: str | Path, event: Mapping[str, Any]) -> dict[str, Any]:
    """Append any audit record as a canonical trajectory sidecar event.

    Existing audit producers may still emit legacy fields.  They are preserved
    alongside the canonical envelope so the migration does not discard data.
    """

    raw = dict(event)
    event_type = str(raw.get("event_type") or "audit_event")
    envelope_fields = {}
    if raw.get("event_id"):
        envelope_fields["event_id"] = raw["event_id"]
    # Older sinks may append only their legacy tool fields.  Infer the
    # minimum canonical relation during migration while leaving the original
    # payload untouched.
    if event_type == "agent_tool_call" and raw.get("tool_name"):
        call_id = str(raw.get("event_id") or _identifier("event"))
        envelope_fields.update({
            "entity_id": call_id, "entity_type": "tool_call",
            "entity_kind": str(raw["tool_name"]), "operation": "execute",
            "parent_entity_id": f"tool:{raw['tool_name']}",
            "source_entity_ids": [f"tool:{raw['tool_name']}"],
            "interaction_id": call_id,
        })
    elif event_type == "agent_tool_result" and raw.get("tool_name"):
        call_id = str(raw.get("call_id") or raw.get("event_id") or "")
        envelope_fields.update({
            "entity_id": f"tool-result:{call_id or raw.get('event_id')}",
            "entity_type": "tool_result", "entity_kind": str(raw["tool_name"]),
            "operation": "return", "parent_entity_id": call_id or None,
            "source_entity_ids": [call_id] if call_id else [],
            "interaction_id": call_id or None,
        })
    canonical = new_event(event_type, raw, **envelope_fields)
    canonical.update(raw)
    path = Path(log_dir) / "trajectory.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with _TRAJECTORY_LOCK:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(canonical, ensure_ascii=False, default=str) + "\n")
    return canonical


__all__ = [
    "EntityTag",
    "EventEnvelope",
    "StateLabel",
    "TraceTag",
    "TrajectoryContext",
    "append_trajectory_event",
    "new_context",
    "new_event",
]
