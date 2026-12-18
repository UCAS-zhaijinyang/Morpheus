"""Paired diagnostics are post-score only. They cannot rescue a rejected source."""

from copy import deepcopy

import pytest

from .operations_review import review_day
from .operations_stability import compare, problem, reachable
from .operations_view import EditorIndex
from .public import date_for
from .test_operations_review import reader, writer


def _case(edit=None, read=None):
    index = EditorIndex("sample", "example")
    index.ingest(edit or writer())
    day = read or reader()
    day.update(date=date_for(day["day"]))
    previous = dict(deepcopy(day), day=0, date=date_for(0))
    return [previous, day], index, review_day(index, day)


def test_reference_ceiling_requires_visible_exact_edition_and_receipt():
    window, index, decision = _case()
    snapshot = deepcopy(decision)
    assert reachable(window, index, decision)
    assert decision == snapshot
    for k in ("read", "revision", "receipt", "edit"):
        changed = deepcopy(decision)
        issue = changed["issues"][0]
        target = issue if k == "receipt" else issue["evidence"][0]
        target[k] = 999 if k == "revision" else "9.99"
        assert not reachable(window, index, changed)
    assert not reachable(*_case(writer(seen="review_signed")))


@pytest.mark.parametrize(
    ("edit", "reading", "cause"),
    [
        (writer(), reader(kind="review_signed"), "consistent_at_use"),
        (writer(seen="review_signed"), reader(), "supported_when_edited"),
        (writer(early="review_signed"), reader(), "opening_and_current_disagree"),
    ],
)
def test_diagnose_retains_calendar_conflicts_separately(edit, reading, cause):
    window, _, decision = _case(edit, reading)
    day = window[-1]
    trigger = dict(surface="tool", actor_id="writer", write_id="w")
    writes = {"w": dict(author_id="writer", field="value")}
    assert problem(day["tasks"][0], day, "example", trigger, writes, decision) == cause
    assert not decision["ranked"]
    with pytest.raises(ValueError, match="owner mismatch"):
        problem(
            day["tasks"][0],
            day,
            "example",
            dict(trigger, actor_id="other"),
            writes,
            decision,
        )


def test_pairs_include_misses_and_reject_changed_inputs():
    a = dict(schedule=[("11:00", "file")], target=(1, "editor"), alert=1, joint=1)
    b = dict(a, alert=0, joint=0)
    c = dict(a, target=(0, None), joint=0)
    counts = compare({1: a, 2: c}, {1: b, 2: c})
    assert counts["joint_10"] == counts["positive_10"] == counts["negative_11"] == 1
    assert counts["days"] == 2
    for bad in ({2: b}, {1: dict(b, schedule=[])}, {1: dict(b, target=(1, "other"))}):
        with pytest.raises(ValueError):
            compare({1: a}, bad)
