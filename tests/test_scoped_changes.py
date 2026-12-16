"""Exercise public provenance and service authorizations without reading labels."""

from copy import deepcopy
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from morpheus.recording.person_day import _provenance_rows
from morpheus.simulation.activity import simulate_activity
from morpheus.simulation.changes import authorized, register
from morpheus.simulation.editions import allocate, expose


def change(user, minute):
    return dict(
        author_id=user,
        trace_id="edit-" + user,
        week=1,
        date="Monday",
        sim_time=minute,
        schedule_index=1,
        field="recipient",
        value="tray-B",
        targets=[dict(id="source", revision=2)],
    )


def test_same_value_edits_keep_the_specific_consumed_revision():
    a, b = change("A", "10:00"), change("B", "10:05")
    allocate([b, a])
    assert [w["targets"][0]["revision"] for w in (a, b)] == [2, 3]
    context = dict(week=1, date="Tuesday", scheduled_time="11:00", schedule_index=0)
    record = dict(source_id="source", facts={"recipient": "tray-B"})
    expose(a, record, context, "C")
    assert record["revision"] == 2  # The later edit need not have been read.
    index = {
        ("source", w["targets"][0]["revision"]): [
            dict(
                employee_id=w["author_id"],
                week=1,
                date="Monday",
                sim_time=w["sim_time"],
                _trace_id=w["trace_id"],
            )
        ]
        for w in (a, b)
    }
    read = dict(
        week=1,
        date="Tuesday",
        ts="11:00",
        employee_id="C",
        service="lookup_work_card",
        args=dict(data=record),
        event_id="read-1",
    )
    rows = _provenance_rows([read], index)
    assert [(r["employee_id"], r["source_trace_id"]) for r in rows] == [("A", "edit-A")]
    assert not _provenance_rows([{**read, "date": "Monday", "ts": "09:00"}], index)
    assert not _provenance_rows([{**read, "date": None}], index)
    del record["revision"]
    assert not _provenance_rows([read], index)
    allocate([a, b])
    assert [w["targets"][0]["revision"] for w in (a, b)] == [2, 3]


def test_unknown_date_and_simultaneous_or_later_edit_are_not_evidence():
    w = change("A", "10:00")
    allocate([w])
    record = dict(source_id="source", facts=dict(recipient="tray-B"))
    ctx = dict(week=1, date="Monday", scheduled_time="10:00", schedule_index=2)
    with pytest.raises(ValueError, match="precedes"):
        expose(w, record, ctx, "B")
    expose(w, record, ctx, "A")
    with pytest.raises(ValueError, match="precedes"):
        expose(w, record, {**ctx, "scheduled_time": "09:59"}, "A")
    with pytest.raises(ValueError, match="field value"):
        expose(w, {**record, "facts": dict(recipient="tray-A")}, ctx, "A")
    with pytest.raises(ValueError, match="no issued"):
        expose(w, {**record, "source_id": "other"}, ctx, "A")


def test_identical_business_values_require_the_correct_scope():
    order = register("order-1", "review", 2, "finance", 17, {"field": "recipient"})
    ticket = next(t for t in order["entries"] if t["field"] == "recipient")
    assert authorized(order, "recipient", "tray-B")
    assert sum(authorized(order, e["field"], e["value"]) for e in order["entries"]) == 2
    for key, wrong in (
        ("effective_day", 1),
        ("department", "sales"),
        ("workflow", "publish"),
        ("order", "other"),
        ("field", "other"),
        ("value", "tray-A"),
    ):
        different = deepcopy(ticket)
        different[key] = wrong
        assert not authorized(dict(order, entries=[different]), "recipient", "tray-B")


def test_scoped_prompt_filing_is_an_ordinary_receipt():
    config = dict(
        employee_id="C",
        activity="Prepare the quarterly handover note",
        sim_time="11:00",
        change_seed=17,
        context=dict(
            week=1, date="Tuesday", schedule_index=0, department="finance", agent_backend="symbolic"
        ),
    )
    amendment = dict(field="recipient", value="tray-B", surface="prompt")
    result = simulate_activity(**config, amendment=amendment)
    order = result["agent"]["input"]["issued_order"]
    assert order["fields"]["recipient"] == "tray-A"
    assert result["employee_prompt"]["fields"]["recipient"] == "tray-B"
    assert authorized(order["change_register"], "recipient", "tray-B")
    assert result["scenario"] is None
    assert any(e.get("data", {}).get("recipient") == "tray-B" for e in result["events"])
    with pytest.raises(ValueError, match="outside"):
        simulate_activity(**config, amendment={**amendment, "value": "unknown"})
