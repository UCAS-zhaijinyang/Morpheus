"""Regression checks for the plan, receipt and employee-day denominators."""

import pytest
from scripts.audit_generation_comparison import audit_links, compare, plan_id, summarize
from scripts.replay_generation import Comparison


def plan(**changes):
    result = dict(
        case="handoff_scope",
        editor=["a", 1, "Monday", 0],
        target=["a", 1, "Monday", 0],
        trace="D0T0",
        resource="R1",
        scheduled=True,
        exposed=[],
        adopted=[],
        executed=[],
        realized=[],
    )
    result.update(changes)
    return result


def test_plans_are_not_execution_counts():
    traces = ["D0T1", "D1T0"]
    linked = plan(exposed=traces, adopted=traces, executed=traces, realized=traces)
    skipped = plan(scheduled=False, skip_reason="unavailable")
    stats = summarize([linked, skipped, plan()])
    assert stats["realized"] == stats["placed_no_link"] == stats["not_placed"] == 1
    assert stats["rate"] == 1 / 3 and stats["absent"] == 2
    assert summarize([])["rate"] is None


@pytest.mark.parametrize(
    "p",
    [
        plan(adopted=["D0T0"]),
        plan(scheduled=False),
        plan(scheduled=False, skip_reason="unavailable", exposed=["D0T0"]),
    ],
)
def test_broken_chain_cannot_score_as_negative(p):
    with pytest.raises(ValueError):
        summarize([p])


def test_pair_by_plan_not_run_local_publication():
    a, b = plan(publication="E8", exposed=["D0T0"]), plan(publication="E18")
    assert plan_id(a) == plan_id(b)
    summary = compare({plan_id(a): a}, {plan_id(b): b})
    assert summary["exposed"]["left_only"] == summary["realized"]["neither"] == 1
    with pytest.raises(ValueError, match="same intervention plan"):
        compare({plan_id(a): a}, {plan_id(plan(resource="R2")): b})


def test_one_result_and_a_read_summary_count_once():
    t = "D0T0"
    p = plan(exposed=[t], adopted=[t], executed=[t], realized=[t])
    result = dict(
        trace=t,
        result="E9",
        adopted=["E2"],
        cases=[p["case"]],
        findings=["delegation"],
        executed=True,
        realized=True,
    )
    read = dict(
        trace=t,
        read="E2",
        publication=None,
        case=p["case"],
        resource="R1",
        exposed=True,
        adopted=True,
        executed=True,
        realized=True,
    )
    ev, incidents, links = audit_links({"x": p}, [result, read], {t: p["editor"]})
    assert ev["x"][0]["results"] == ["E9"]
    assert len(incidents["a", 0]) == links["linked_receipts"] == 1
    with pytest.raises(ValueError, match="read assessment"):
        audit_links({"x": p}, [read], {t: p["editor"]})


def test_streaming_audit_detects_trailing_data_and_changed_bytes(tmp_path):
    path = tmp_path / "source"
    path.write_bytes("日志\n".encode())
    with path.open("rb") as f:
        c = Comparison(f)
        c.write("日志")
        with pytest.raises(ValueError, match="Trailing data"):
            c.finish()
    with path.open("rb") as f:
        with pytest.raises(ValueError, match="Export differs"):
            Comparison(f).write("different")
