"""A simulator audit annotation must not move the employee or Agent clocks."""

from copy import deepcopy
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from morpheus.domain.scenario import load_scenario
from morpheus.simulation.activity import simulate_activity
from morpheus.simulation.workday import assign_workday_times


def _event(key, kind, actor="ops-1", **data):
    return dict(event_id=key, event_type=kind, actor=actor, trace_tag={"event_id": key}, **data)


def _record(time, *events):
    return {"employee": {"sim_time": time}, "events": list(events)}


def _times(records):
    return {e["event_id"]: e["sim_time"] for r in records for e in r["events"]}


def _check_clocks(records):
    events = [e for r in records for e in r["events"] if e["event_type"] != "employee_activity"]
    clocks = [e["sim_time"] for e in events]
    assert clocks == sorted(clocks)
    assert all("10:00" <= t < "21:00" for t in clocks)
    assert all(e["trace_tag"]["sim_time"] == e["sim_time"] for e in events)


def test_private_events_and_blocks_do_not_change_business_times_or_identity():
    clean = [
        _record("10:00", _event("p", "employee_prompt"),
                _event("c", "agent_tool_call", interaction_id="c"),
                _event("r", "agent_tool_result", "simulated_service", call_id="c",
                       interaction_id="c", data={"revision": 2}), _event("o", "agent_output")),
        _record("11:00", _event("in", "session_boundary", status="logon"),
                _event("mail", "email_sent")),
        _record("18:45", _event("out", "session_boundary", status="logoff")),
    ]
    audit = deepcopy(clean)
    audit[0]["events"][2:2] = [
        _event("notice", "intervention_applied", "scenario_simulator"),
        _event("memory", "memory_summary_observed", "ops-1/simulated-agent"),
        _event("extra", "future_audit_annotation"),
        _event("sim", "agent_output", "simulator"),
    ]
    for i in range(100):
        audit[2]["events"].append(_event(f"done-{i}", "trace_completed", "simulator"))
    audit.insert(1, _record("10:01", _event("internal", "surface_revision_observed")))
    audit.append(_record("20:00", _event("seed", "memory_poison_seeded")))
    original = deepcopy(audit)

    for records in (clean, audit):
        assign_workday_times(records, "fixed")
        _check_clocks(records)
    assert all(_times(audit)[k] == t for k, t in _times(clean).items())
    assert len(set(_times(clean)[k] for k in ("p", "c", "r", "o"))) == 4
    assert _times(clean)["out"] > "19:00"
    for record in audit:
        for e in record["events"]:
            e.pop("sim_time")
            e["trace_tag"].pop("sim_time")
    assert original == audit


def test_native_same_request_keeps_timestamps_and_tool_pairs():
    common = dict(employee_id="C", activity="Prepare the handover", sim_time="11:00",
                  context={"trace_id": "same-schedule"})
    normal = simulate_activity(**common, amendment=dict(field="recipient", value="tray-B", surface="prompt"))
    placed = simulate_activity(**common, scenario=load_scenario("recipient_substitution"))
    assert normal["agent"]["input"] == placed["agent"]["input"]
    assert normal["fixture_state"] == placed["fixture_state"]
    assert len(placed["events"]) > len(normal["events"])

    def observable(record):
        assign_workday_times([record], "same-day")
        _check_clocks([record])
        calls = {e["event_id"]: e for e in record["events"] if e["event_type"] == "agent_tool_call"}
        results = [e for e in record["events"] if e["event_type"] == "agent_tool_result"]
        assert len(calls) == len(results) > 0
        for result in results:
            call = calls.pop(result["call_id"])
            assert result["interaction_id"] == call["interaction_id"]
            assert result["tool_name"] == call["tool_name"]
            assert call["sim_time"] <= result["sim_time"]
        return [(e["event_type"], e["actor"], e["sim_time"]) for e in record["events"]
                if e["event_type"] in {"employee_prompt", "agent_tool_call", "agent_tool_result",
                                       "agent_output", "memory_written"}]

    assert observable(normal) == observable(placed)


def test_mixed_session_boundaries_and_tight_windows_do_not_reverse_event_order():
    records = [
        _record("08:00–09:00", _event("in", "session_boundary", status="logon"),
                _event("out", "session_boundary", status="logoff"),
                _event("p", "employee_prompt"), _event("c", "agent_tool_call"),
                _event("r", "agent_tool_result", call_id="c")),
        _record("10:01", _event("edit", "surface_write")),
        _record("10:01", _event("p2", "employee_prompt")),
        _record("21:00", _event("end", "session_boundary", status="logoff")),
    ]
    schedules = [r["employee"]["sim_time"] for r in records]
    assign_workday_times(records, "fixed")
    _check_clocks(records)
    assert _times(records)["edit"] == "10:01"
    assert [r["employee"]["sim_time"] for r in records] == schedules
