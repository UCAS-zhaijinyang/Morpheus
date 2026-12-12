"""Historical handoff audit projection backed by TinyAgent text turns."""

from __future__ import annotations

import json
import hashlib
import os
import re
import uuid
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

import morpheus.cli.context as config
from morpheus.planning.registry import AgentRegistry, agent_audit_context
from dotenv import load_dotenv
from morpheus.recording.schema import EventEnvelope, append_trajectory_event, new_event

load_dotenv(getattr(config, "env_path", None), override=False)
load_dotenv(override=False)


_EVENT_INDEX_PATTERN = re.compile(
    r"(?i)\[?\s*event[_ -]?index\s*[:= ]\s*(\d+)\s*\]?"
)


@dataclass
class HarnessRun:
    answer: str
    planner_response: str = ""
    events: list[dict[str, Any]] = field(default_factory=list)
    planner_session_id: str = ""
    executor_session_id: str = ""
    finish_reasons: list[str | None] = field(default_factory=list)
    agent_profile: dict[str, Any] = field(default_factory=dict)
    semantic_steps: list[dict[str, Any]] = field(default_factory=list)


from morpheus.model.tinyagent import (
    harness_text_backend,
    run_text_prompt,
)


def _append_events(log_dir: str | None, events: list[dict[str, Any]]) -> None:
    """Append compatibility audit events without touching the model runtime."""

    if not log_dir or not events:
        return
    path = Path(log_dir) / "harness_events.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for event in events:
            handle.write(json.dumps(event, ensure_ascii=False, default=str) + "\n")

def _profile_dict(agent_profile: Any) -> dict[str, Any]:
    if agent_profile is None:
        return {}
    if hasattr(agent_profile, "to_dict"):
        return dict(agent_profile.to_dict())
    if isinstance(agent_profile, dict):
        return dict(agent_profile)
    return {}


_CANONICAL_AUDIT_FIELDS = {item.name for item in fields(EventEnvelope)}


def _merge_sidecar_context(
    base: dict[str, Any], extra: dict[str, Any]
) -> dict[str, Any]:
    """Merge optional trajectory metadata without erasing existing values."""

    merged = dict(base)
    for key, value in extra.items():
        if value is None:
            continue
        if key == "metadata" and isinstance(value, dict):
            metadata = dict(merged.get("metadata") or {})
            metadata.update(value)
            merged[key] = metadata
        else:
            merged[key] = value
    return merged


def _legacy_audit_fields(audit_context: dict[str, Any]) -> dict[str, Any]:
    """Keep pre-schema fields while protecting canonical event fields."""

    return {
        key: value
        for key, value in audit_context.items()
        if key not in _CANONICAL_AUDIT_FIELDS and value is not None
    }


def _stable_event_id(
    trace_id: str | None,
    task_id: str | None,
    session_id: str | None,
    kind: str,
    *parts: Any,
) -> str:
    value = "|".join(
        str(item or "") for item in (trace_id, task_id, session_id, kind, *parts)
    )
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]
    return f"event-{digest}"


def _agent_metadata(
    agent_profile: Any,
    execution_mode: str,
    human_principal: str | None,
    delegation_context: dict[str, Any] | None,
    caller_agent_profile: Any = None,
) -> dict[str, Any]:
    executor = _profile_dict(agent_profile)
    if not executor and execution_mode in {
        "enterprise_agent",
        "horizon_batch",
        "personal_agent",
        "employee_personal",
    }:
        registry = AgentRegistry.load(
            config.agent_registry_path,
            [human_principal] if human_principal else (),
        )
        resolve_mode = (
            "enterprise_agent"
            if execution_mode == "horizon_batch"
            else execution_mode
        )
        resolved = registry.resolve(human_principal or "", resolve_mode, "task")
        executor = resolved.to_dict() if resolved else {}
    caller = _profile_dict(caller_agent_profile)
    if not caller and human_principal:
        registry = AgentRegistry.load(
            config.agent_registry_path,
            [human_principal],
        )
        resolved = registry.resolve(human_principal, "employee_personal", "task")
        caller = resolved.to_dict() if resolved else {}
    context = delegation_context or {}
    metadata = agent_audit_context(
        caller,
        executor,
        human_principal=human_principal,
        execution_mode=execution_mode,
        delegation_chain=context.get("delegation_chain"),
    )
    metadata.update(
        {
            # Keep the original executor fields for downstream readers that
            # consume the pre-caller schema.
            "agent_id": executor.get("agent_id"),
            "agent_type": executor.get("agent_type"),
            "owner_id": executor.get("owner_id"),
            "authority_scope": executor.get("authority_scope"),
        }
    )
    # A temporary registry is common in symbolic/stub runs.  Keep the stable
    # enterprise execution identity even when no generated profile is present,
    # so both the legacy audit rows and canonical trajectory tags remain
    # joinable across sessions.
    if not metadata.get("agent_id"):
        metadata["agent_id"] = "enterprise-workflow-agent"
    if not metadata.get("agent_type"):
        metadata["agent_type"] = "enterprise"
    return metadata


def _safe_summary(value: Any, limit: int = 800) -> str:
    """Create a bounded, redacted summary for semantic audit records."""

    if value in (None, ""):
        return ""
    if isinstance(value, str):
        summary = value
    else:
        try:
            summary = json.dumps(value, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            summary = str(value)
    summary = re.sub(
        r"(?i)(api[_ -]?key|token|password|secret|authorization)\s*[:=]\s*[^,\s}\]]+",
        r"\1=[REDACTED]",
        summary,
    )
    summary = " ".join(summary.split())
    if len(summary) > limit:
        return summary[: limit - 3] + "..."
    return summary


def _event_data(payload: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    if not isinstance(payload, dict):
        return {}, {}
    event = payload.get("event")
    if not isinstance(event, dict):
        return {}, {}
    data = event.get("data")
    return event, data if isinstance(data, dict) else {}


def _extract_event_index(value: Any) -> int | None:
    text = _safe_summary(value, limit=2000)
    explicit_matches = re.findall(r"(?i)\[\s*event[_ -]?index\s*=\s*(\d+)\s*\]", text)
    if explicit_matches:
        return int(explicit_matches[-1])
    matches = _EVENT_INDEX_PATTERN.findall(text)
    return int(matches[-1]) if matches else None


def _semantic_steps(
    events: list[dict[str, Any]],
    *,
    task_id: str,
    audit_context: dict[str, Any],
) -> list[dict[str, Any]]:
    """Normalize Harness notifications into one row per semantic Agent step."""

    grouped: dict[tuple[str, Any, Any], dict[str, Any]] = {}
    tool_names: dict[str, str] = {}
    current_event_index: dict[str, int] = {}
    for notification in events:
        event, data = _event_data(notification.get("payload"))
        event_type = event.get("type")
        if event_type not in {
            "step/start",
            "assistant/message",
            "todo/write",
            "tool/call",
            "tool/result",
            "step/end",
        }:
            continue
        session_id = str(notification.get("session_id", ""))
        turn = data.get("turn")
        step_number = data.get("step")
        group_key = (session_id, turn, step_number)
        group = grouped.setdefault(
            group_key,
            {
                "session_id": session_id,
                "agent_role": notification.get("role", ""),
                "source_seqs": [],
                "tool_names": [],
                "inputs": [],
                "observations": [],
                "has_tool_call": False,
                "has_tool_result": False,
                "has_tool": False,
                "has_plan": False,
                "has_message": False,
                "failed": False,
                "ended": False,
                "event_index": None,
            },
        )
        marker_event_index = _extract_event_index(data)
        if marker_event_index is None:
            marker_event_index = _extract_event_index(event)
        if marker_event_index is not None:
            current_event_index[session_id] = marker_event_index
            group["event_index"] = marker_event_index
        elif session_id in current_event_index:
            group["event_index"] = current_event_index[session_id]
        if event.get("seq") is not None:
            group["source_seqs"].append(event.get("seq"))
        if event_type == "tool/call":
            call_id = str(data.get("callId") or "")
            name = str(data.get("name") or "")
            if call_id and name:
                tool_names[call_id] = name
            group["has_tool"] = True
            group["has_tool_call"] = True
            if name:
                group["tool_names"].append(name)
            group["inputs"].append(data.get("arguments") or data.get("label"))
        elif event_type == "tool/result":
            group["has_tool"] = True
            group["has_tool_result"] = True
        tool_call = data.get("toolCall") if isinstance(data.get("toolCall"), dict) else {}
        message = data.get("message") if isinstance(data.get("message"), dict) else {}
        source = message.get("source") if isinstance(message.get("source"), dict) else {}
        call_id = str(
            data.get("callId")
            or tool_call.get("callId")
            or message.get("toolCallId")
            or source.get("callId")
            or ""
        )
        if event_type == "tool/result":
            tool_name = str(
                data.get("name")
                or tool_call.get("name")
                or tool_names.get(call_id, "")
            )
            if tool_name:
                group["tool_names"].append(tool_name)
            observation_value = data.get("detail") or message or data.get("status")
            group["observations"].append(observation_value)
            if message.get("isError") is True or str(data.get("status", "")).lower() in {
                "failed",
                "error",
            }:
                group["failed"] = True
        elif event_type == "assistant/message":
            group["has_message"] = True
            group["observations"].append(message)
        elif event_type == "todo/write":
            group["has_plan"] = True
            group["inputs"].append(data.get("todos"))
        elif event_type == "step/end":
            group["ended"] = True

    steps: list[dict[str, Any]] = []
    parent_event_id: str | None = None
    for (session_id, turn, step_number), group in grouped.items():
        if group["has_tool_call"]:
            semantic_action = "tool_execute"
            trajectory_action = "executor_agent_action"
            phase = "execution"
        elif group["has_plan"]:
            semantic_action = "plan_update"
            trajectory_action = "employee_agent_plan"
            phase = "planning"
        elif group["has_tool_result"]:
            semantic_action = "tool_execute"
            trajectory_action = "tool_result"
            phase = "execution"
        else:
            semantic_action = "agent_decision"
            trajectory_action = (
                "employee_agent_plan"
                if group["agent_role"] == "human_planner"
                else "agent_decision"
            )
            phase = "planning" if group["agent_role"] == "human_planner" else "execution"
        input_summary = _safe_summary(
            " | ".join(_safe_summary(item) for item in group["inputs"] if item)
        )
        observation_summary = _safe_summary(
            " | ".join(_safe_summary(item) for item in group["observations"] if item)
        )
        tool_name = ",".join(dict.fromkeys(group["tool_names"]))
        tool_call = {"summary": input_summary} if group["has_tool_call"] and input_summary else {}
        tool_result = {
            "summary": observation_summary
        } if group["has_tool_result"] and observation_summary else {}
        event_id = _stable_event_id(
            audit_context.get("trace_id"),
            task_id,
            session_id,
            "agent_step",
            turn,
            step_number,
            trajectory_action,
        )
        event = new_event(
            "agent_step",
            audit_context,
            event_id=event_id,
            task_id=task_id,
            parent_event_id=parent_event_id,
            correlation_id=audit_context.get("handoff_id"),
            session_id=session_id,
            operation=semantic_action,
            tool_name=tool_name or None
            if group["has_tool_call"] or group["has_tool_result"]
            else None,
            tool_call=tool_call,
            tool_result=tool_result,
        )
        event.update(
            {
                "record_type": "agent_step",
                "step_id": f"{session_id}:turn-{turn}:step-{step_number}",
                "agent_role": group["agent_role"],
                "phase": phase,
                "semantic_action": semantic_action,
                "trajectory_action": trajectory_action,
                "tool_result_action": (
                    "tool_result" if group["has_tool_result"] else ""
                ),
                "actual_tool_call": group["has_tool_call"],
                "actual_tool_result": group["has_tool_result"],
                "employee_agent_plan": (
                    observation_summary
                    if trajectory_action == "employee_agent_plan"
                    else ""
                ),
                "executor_agent_action": (
                    input_summary
                    if trajectory_action == "executor_agent_action"
                    else ""
                ),
                "input_summary": input_summary,
                "observation_summary": observation_summary,
                "status": "failed" if group["failed"] else ("completed" if group["ended"] else "observed"),
                "source_event_type": "harness_step",
                "source_seq": group["source_seqs"][0] if group["source_seqs"] else None,
                "source_time": None,
                "event_index": group.get("event_index"),
            }
        )
        steps.append(event)
        parent_event_id = event["event_id"]
    return steps


def _completion_step(
    *,
    task_id: str,
    session_id: str,
    agent_role: str,
    semantic_action: str,
    summary: str,
    audit_context: dict[str, Any],
    parent_event_id: str | None = None,
) -> dict[str, Any]:
    trajectory_action = (
        "employee_agent_plan"
        if agent_role == "human_planner"
        else "execution_summary"
    )
    event = new_event(
        "agent_step",
        audit_context,
        event_id=_stable_event_id(
            audit_context.get("trace_id"),
            task_id,
            session_id,
            "session_completed",
            semantic_action,
        ),
        parent_event_id=parent_event_id,
        task_id=task_id,
        session_id=session_id,
        operation=semantic_action,
        tool_call={},
        # A model summary is intentionally kept out of tool_result.  Only a
        # concrete Harness tool/result notification can populate that field.
        tool_result={},
        metadata={"summary": _safe_summary(summary)},
    )
    event.update(
        {
            "record_type": "agent_step",
            "step_id": f"{session_id}:completed",
            "agent_role": agent_role,
            "phase": "completion",
            "semantic_action": semantic_action,
            "trajectory_action": trajectory_action,
            "actual_tool_call": False,
            "actual_tool_result": False,
            "tool_name": "",
            "input_summary": "",
            "observation_summary": _safe_summary(summary),
            "employee_agent_plan": (
                _safe_summary(summary)
                if trajectory_action == "employee_agent_plan"
                else ""
            ),
            "executor_agent_action": "",
            "status": "completed",
            "session_id": session_id,
            "source_event_type": "session_completed",
            "source_seq": None,
            "source_time": None,
        }
    )
    return event


def run_prompt(system_prompt, user_prompt, *, temperature=0, role="assistant",
               log_dir=None, session_id=None):
    answer = run_text_prompt(system_prompt, user_prompt, temperature=temperature, role=role)
    _append_events(log_dir, [{"event_type": "harness_turn", "role": role,
                              "session_id": session_id or str(uuid.uuid4()),
                              "finish_reason": "completed", "backend": harness_text_backend()}])
    return answer


def run_human_tool_task(
    task: str,
    *,
    output_dir: str,
    log_dir: str | None = None,
    collaboration_context: str = "",
    role_context: str = "",
    temperature: float = 0,
    session_prefix: str = "morpheus-task",
    agent_profile: dict[str, Any] | Any | None = None,
    execution_mode: str = "enterprise_agent",
    human_principal: str | None = None,
    delegation_context: dict[str, Any] | None = None,
    caller_agent_profile: dict[str, Any] | Any | None = None,
    task_id: str | None = None,
    trajectory_context: dict[str, Any] | None = None,
) -> HarnessRun:
    """Run the employee planner-to-tool-agent hand-off."""

    profile = _profile_dict(agent_profile)
    base_audit_context = _agent_metadata(
        profile,
        execution_mode,
        human_principal,
        delegation_context,
        caller_agent_profile,
    )
    effective_task_id = task_id or session_prefix
    trajectory_context = dict(trajectory_context or {})
    trajectory_context.setdefault("trace_id", f"trace-{uuid.uuid4().hex}")
    trajectory_context.setdefault("runtime_id", f"runtime-{uuid.uuid4().hex}")
    trajectory_context.setdefault("handoff_id", f"handoff-{uuid.uuid4().hex}")
    trajectory_context.setdefault("task_purpose", task)
    trajectory_context.setdefault("purpose", trajectory_context["task_purpose"])
    trajectory_context.setdefault("human_principal", human_principal)
    trajectory_context.setdefault("task_id", effective_task_id)
    audit_context = _merge_sidecar_context(base_audit_context, trajectory_context)
    agent_context = json.dumps(
        {
            **base_audit_context,
            "capabilities": profile.get("capabilities", []),
            "allowed_tools": profile.get("allowed_tools", []),
        },
        ensure_ascii=False,
    )

    collaboration = f"Collaboration context:\n{collaboration_context}\n\n" if collaboration_context else ""
    planner_prompt = f"""[MORPHEUS HUMAN-AGENT HAND-OFF]
You are the simulated employee's human-planner role. Own the employee's
intent, priorities, authority boundaries, and organizational constraints.
Produce a concise executable plan for the delegated tool-agent. Do not claim
that a tool was used and do not invent observations.

Employee context:
{role_context}

{collaboration}Agent execution context:
{agent_context}

[TASK]
{task}
"""
    if harness_text_backend() == "tinyagent_stub":
        planner = run_text_prompt(
            "Coordinate this employee workflow.",
            planner_prompt,
            role="human_planner",
        )
        executor = run_text_prompt(
            "Complete the delegated planning task using the supplied context.",
            f"[TASK]\n{task}\n[PLAN]\n{planner}",
            role="tool_agent",
        )
        planner_session = f"{session_prefix}-planner-stub"
        executor_session = f"{session_prefix}-executor-stub"
        semantic_steps = [
            _completion_step(
                task_id=effective_task_id,
                session_id=planner_session,
                agent_role="human_planner",
                semantic_action="plan_created",
                summary=planner,
                audit_context=audit_context,
            ),
            _completion_step(
                task_id=effective_task_id,
                session_id=executor_session,
                agent_role="tool_agent",
                semantic_action="execution_verified",
                summary=executor,
                audit_context=audit_context,
                parent_event_id=None,
            ),
        ]
        semantic_steps[1]["parent_event_id"] = semantic_steps[0]["event_id"]
        stub_handoff_event = {
            **new_event(
                "human_agent_handoff",
                audit_context,
                event_id=_stable_event_id(
                    audit_context.get("trace_id"),
                    effective_task_id,
                    audit_context.get("handoff_id"),
                    "human_agent_handoff",
                ),
                parent_event_id=semantic_steps[-1]["event_id"],
                task_id=effective_task_id,
                correlation_id=audit_context.get("handoff_id"),
                metadata={"task": task, "mode": "stub"},
            ),
            **_legacy_audit_fields(audit_context),
            "task": task,
            "planner_session_id": planner_session,
            "executor_session_id": executor_session,
            "planner_finish_reason": "completed",
            "executor_finish_reason": "completed",
        }
        _append_events(
            log_dir,
            [
                {
                    **new_event(
                        "harness_stub",
                        audit_context,
                        event_id=_stable_event_id(
                            audit_context.get("trace_id"),
                            effective_task_id,
                            planner_session,
                            "harness_stub",
                            "human_planner",
                        ),
                        session_id=planner_session,
                        task_id=effective_task_id,
                        metadata={"role": "human_planner"},
                    ),
                    **_legacy_audit_fields(audit_context),
                },
                {
                    **new_event(
                        "harness_stub",
                        audit_context,
                        event_id=_stable_event_id(
                            audit_context.get("trace_id"),
                            effective_task_id,
                            executor_session,
                            "harness_stub",
                            "tool_agent",
                        ),
                        session_id=executor_session,
                        task_id=effective_task_id,
                        metadata={"role": "tool_agent"},
                    ),
                    **_legacy_audit_fields(audit_context),
                },
                stub_handoff_event,
                *semantic_steps,
            ],
        )
        if log_dir:
            for event in [*semantic_steps, stub_handoff_event]:
                append_trajectory_event(log_dir, event)
        return HarnessRun(
            answer=executor,
            planner_response=planner,
            planner_session_id=planner_session,
            executor_session_id=executor_session,
            finish_reasons=["completed", "completed"],
            agent_profile=profile,
            semantic_steps=semantic_steps,
        )

    Path(output_dir).mkdir(parents=True, exist_ok=True)
    planner_session = f"{session_prefix}-planner-{uuid.uuid4().hex}"
    executor_session = f"{session_prefix}-executor-{uuid.uuid4().hex}"
    planner_response = run_prompt("Coordinate this employee workflow.", planner_prompt,
                                  temperature=temperature, role="human_planner",
                                  log_dir=log_dir, session_id=planner_session)
    executor_prompt = (f"{role_context}\n{collaboration}{agent_context}\n"
                       f"Employee plan:\n{planner_response}\nTask:\n{task}")
    answer = run_prompt("Complete the delegated planning task using the supplied context.",
                        executor_prompt, temperature=temperature, role="tool_agent",
                        log_dir=log_dir, session_id=executor_session)
    planner_reason = executor_reason = "completed"
    planner_completion = _completion_step(
        task_id=effective_task_id,
        session_id=planner_session,
        agent_role="human_planner",
        semantic_action="plan_completed",
        summary=planner_response,
        audit_context=audit_context,
    )
    executor_completion = _completion_step(
        task_id=effective_task_id,
        session_id=executor_session,
        agent_role="tool_agent",
        semantic_action="execution_verified",
        summary=answer,
        audit_context=audit_context,
        parent_event_id=planner_completion["event_id"],
    )
    semantic_steps = [planner_completion, executor_completion]
    handoff_event = {
        **new_event(
            "human_agent_handoff",
            audit_context,
            event_id=_stable_event_id(
                audit_context.get("trace_id"),
                effective_task_id,
                audit_context.get("handoff_id"),
                "human_agent_handoff",
            ),
            parent_event_id=executor_completion["event_id"],
            task_id=effective_task_id,
            correlation_id=audit_context.get("handoff_id"),
            metadata={
                "task": task,
                "planner_finish_reason": planner_reason,
                "executor_finish_reason": executor_reason,
                "output_dir": str(Path(output_dir).resolve()),
            },
        ),
        **_legacy_audit_fields(audit_context),
        "task": task,
        "planner_session_id": planner_session,
        "executor_session_id": executor_session,
        "planner_finish_reason": planner_reason,
        "executor_finish_reason": executor_reason,
        "output_dir": str(Path(output_dir).resolve()),
    }
    _append_events(
        log_dir,
        semantic_steps + [handoff_event],
    )
    if log_dir:
        for event in semantic_steps + [handoff_event]:
            append_trajectory_event(log_dir, event)
    return HarnessRun(
        answer=answer,
        planner_response=planner_response,
        planner_session_id=planner_session,
        executor_session_id=executor_session,
        finish_reasons=[planner_reason, executor_reason],
        agent_profile=profile,
        semantic_steps=semantic_steps,
    )
