"""An offline audit must not turn a visible edit into a positive or a nomination."""

import pytest
from . import context_report as report
from .contextual import ContextInvestigation
from .development import make_case


def test_public_previews_keep_reference_identity_and_business_values():
    a = "snapshot#" + "A" * 16
    b = "snapshot#" + "B" * 16
    assert report.canonical([a, a]) == report.canonical([b, b])
    assert report.canonical([a, a]) != report.canonical([a, b])
    assert report.canonical([a, "reviewed"]) != report.canonical([b, "draft"])


def test_diagnosis_counts_only_delivered_cited_edits_without_changing_the_decision(
    monkeypatch,
):
    db, window = make_case(5)
    inv = ContextInvestigation(db, window)
    inv.record([dict(tool="get_version_history", ref="1.7")])
    monkeypatch.setattr(db, "history", lambda *a: pytest.fail("no further lookups"))
    result = dict(score=0.21, candidates=[], source_checks=[], citations=["1.7", "1.9"])
    assert report.disclosed_support(inv, result) == dict(
        disclosed_rows=1,
        supported_with_actual_citations=1,
        investigator_alert=False,
        proposed_edits=0,
        accepted_edits=0,
    )
    assert result["candidates"] == [] and result["score"] == 0.21
    result["citations"].pop()
    assert report.disclosed_support(inv, result)["supported_with_actual_citations"] == 0


def test_missing_or_duplicate_counterfactual_rejected():
    rows = [dict(case=c) for c in report.VARIANTS]
    for wrong in (rows[1:], rows + [rows[-1]]):
        with pytest.raises(ValueError, match="missing or duplicate"):
            report.contrast_pairs(wrong)
