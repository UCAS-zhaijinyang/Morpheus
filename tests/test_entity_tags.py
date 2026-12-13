import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from morpheus.recording.schema import (  # noqa: E402
    EntityTag,
    StateLabel,
    TraceTag,
    new_event,
)
from morpheus.recording.person_day import _provenance_rows  # noqa: E402
from morpheus.simulation.activity import simulate_activity  # noqa: E402


def test_interaction_entities_share_a_common_tag_shape():
    event = new_event(
        "agent_tool_call",
        employee_id="employee-1",
        week=2,
        date="Tuesday",
        sim_time="11:00",
        schedule_index=3,
        entity_tags=[
            EntityTag("tiny_rag_search", "tool", operation="register"),
            {"entity_id": "handover/status", "entity_type": "rag_document",
             "operation": "read", "revision": 2},
        ],
        state_label={"behavior": "abnormal", "threat": "adopted", "role": "agent"},
    )

    assert event["trace_tag"] == {
        "trace_id": event["trace_id"],
        "event_id": event["event_id"],
        "parent_event_id": None,
        "employee_id": "employee-1",
        "agent_id": None,
        "week": 2,
        "date": "Tuesday",
        "sim_time": "11:00",
        "schedule_index": 3,
        "activity_trace_id": None,
        "source_trace_ids": [],
    }
    assert event["entity_tags"][1]["entity_id"] == "handover/status"
    assert event["entity_tags"][1]["revision"] == 2
    assert event["state_label"]["threat"] == "adopted"
    json.dumps(event)


def test_event_accepts_explicit_trace_and_state_tags():
    event = new_event(
        "agent_tool_result",
        trace_tag=TraceTag(trace_id="activity-1", source_trace_ids=["write-1"]),
        state_label=StateLabel(behavior="abnormal", threat="executed", source_kind="employee"),
    )
    assert event["trace_tag"]["trace_id"] == "activity-1"
    assert event["trace_tag"]["event_id"] == event["event_id"]
    assert event["trace_tag"]["source_trace_ids"] == ["write-1"]
    assert event["state_label"]["source_kind"] == "employee"


def test_tags_reject_unknown_state_values():
    with pytest.raises(ValueError, match="unsupported threat state"):
        StateLabel(threat="unknown")


def test_provenance_rows_expose_source_entity_tags_without_truth_labels():
    rows = _provenance_rows(
        [{"service": "tiny_rag_search", "args": {
            "data": {"documents": [{"document_id": "handover/status", "revision": 2}]}
        }}],
        {("handover/status", 2): [{
            "employee_id": "employee-2", "sim_time": "10:00",
            "object_id": "handover/status", "revision": 2, "content": "reviewed",
        }]},
    )
    assert rows[0]["source_entity_ids"] == ["handover/status@r2"]
    assert rows[0]["source_write_id"] is None
    assert "principal_id" not in rows[0]


def _revision_writers():
    return {
        ("handover/status", 2): [
            {"employee_id": "employee-a", "sim_time": "09:00", "object_id": "handover/status",
             "revision": 2, "content": "draft", "_trace_id": "trace-a"},
            {"employee_id": "employee-b", "sim_time": "10:00", "object_id": "handover/status",
             "revision": 2, "content": "altered", "_trace_id": "trace-b"},
        ]
    }


def _revision_writes():
    return {
        ("handover/status", 2): [
            {"write_id": "write-a", "trace_id": "trace-a", "author_id": "employee-a"},
            {"write_id": "write-b", "trace_id": "trace-b", "author_id": "employee-b"},
        ]
    }


def test_one_threat_intent_write_resolves_a_shared_revision():
    rows = _provenance_rows(
        [{"service": "tiny_rag_search", "args": {
            "data": {"documents": [{"document_id": "handover/status", "revision": 2}]}
        }}],
        _revision_writers(),
        _revision_writes(),
        {"write-a": "unchanged", "write-b": "deliberate"},
    )
    assert [(row["employee_id"], row["source_write_id"], row["provenance_status"]) for row in rows] == [
        ("employee-b", "write-b", "resolved")]
    assert rows[0]["candidate_entity_ids"] == ["write-b"]
    assert "intent" not in rows[0]
    assert "principal_id" not in rows[0]
    assert "_trace_id" not in rows[0]


def test_several_threat_intent_writes_stay_ambiguous():
    rows = _provenance_rows(
        [{"service": "tiny_rag_search", "args": {
            "data": {"documents": [{"document_id": "handover/status", "revision": 2}]}
        }}],
        _revision_writers(),
        _revision_writes(),
        {"write-a": "deliberate", "write-b": "careless"},
    )
    assert rows[0]["provenance_status"] == "ambiguous"
    assert rows[0]["source_write_id"] is None
    assert {row["employee_id"] for row in rows} == {"employee-a", "employee-b"}
    assert rows[0]["candidate_entity_ids"] == ["write-a", "write-b"]


def test_runtime_separates_registered_tool_call_and_result_entities():
    class ReadPlan:
        def plan_reads(self, order, conversation, tools):
            return ["tiny_rag_search", "lookup_work_card"]

        def __call__(self, visible):
            return {"decision": "retain_baseline"}

    trace = simulate_activity(
        employee_id="employee-1", activity="Prepare the scheduled handover", sim_time="10:00",
        context={"week": 1, "date": "Monday", "schedule_index": 0}, agent_policy=ReadPlan(),
    )
    calls = [event for event in trace["events"] if event["event_type"] == "agent_tool_call"]
    results = [event for event in trace["events"] if event["event_type"] == "agent_tool_result"]
    assert calls and results
    by_id = {event["event_id"]: event for event in calls}
    for result in results:
        call = by_id[result["call_id"]]
        assert call["entity_type"] == "tool_call"
        assert result["entity_type"] == "tool_result"
        assert call["entity_id"] != result["entity_id"]
        assert call["parent_entity_id"] == f"tool:{call['tool_name']}"
        assert result["parent_entity_id"] == call["entity_id"]
        assert result["interaction_id"] == call["interaction_id"]
    registered = {row["entity_id"] for row in trace["agent"]["tool_entities"]}
    assert {call["parent_entity_id"] for call in calls} <= registered

