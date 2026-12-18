from copy import deepcopy
import pytest

from .development import make_case
from .observations import timeline, outline
from .pipeline import pipeline_counts
from .public import METHODS
from .tagged import TaggedInvestigation


def test_versions_are_observed_not_a_hidden_origin_or_preselected_field():
    db, w = make_case(6)
    other = dict(
        db.edits[0], editor="ops-11", ref="Wother", field="disposition", value="hold"
    )
    db.edits.extend(
        [
            other,
            dict(other, revision=1, ref="Wold"),
            dict(other, time="10:12", ref="Wfuture"),
        ]
    )
    a = TaggedInvestigation(db, w)
    assert not a.disclosed and "ops-11" not in str(a.messages())
    assert a.valid_request(dict(tool="get_version_history", ref="1.6"))
    assert not a.valid_request(dict(tool="get_version_history", ref="1.1"))
    assert not a.valid_request(
        dict(tool="get_version_history", ref="1.7", editor="ops-11")
    )
    q = dict(tool="get_version_history", ref="1.7")
    assert a.valid_request(q) and not a.disclosed
    a.record([q])
    assert set(a.disclosed.values()) == {"ops-8", "ops-3", "ops-11"}
    assert set(k for r, k in a.disclosed).isdisjoint({"Wold", "Wfuture"})
    assert "template/filing@r2" in timeline(w[0]) and "template/filing@r2" in outline(
        w[0]
    )
    cand = lambda e: dict(employee=e["editor"], edit=e["ref"], read="1.7")
    verdict = dict(
        cmd="FINAL",
        score=0.8,
        rationale="unit",
        citations=["1.7", "1.9"],
        candidates=[cand(db.edits[0])],
    )
    assert a.accept(verdict)
    assert not a.accept(dict(verdict, citations=["1.7"]))
    assert not a.accept(dict(verdict, candidates=[cand(other)]))
    assert not a.accept(dict(verdict, candidates=[dict(cand(db.edits[0]), read="1.5")]))
    for value in ("draft", False):
        db2, w2 = deepcopy((db, w))
        w2[0]["tasks"][0]["events"][8]["args"]["data"]["receipt"]["entries"][0][
            "record_value"
        ] = value
        b = TaggedInvestigation(db2, w2)
        b.record([q])
        assert not b.accept(verdict)


def test_no_attribution_from_receipt_without_completed_action_or_user_evidence():
    for i in (2, 4):
        db, w = make_case(i)
        a = TaggedInvestigation(db, w)
        a.record([dict(tool="get_employee_schedule")])
        c = dict(employee="ops-1", read="1.1", edit=None)
        v = dict(
            cmd="FINAL",
            score=0.8,
            rationale="unit",
            citations=["1.1", "1.9"],
            candidates=[c],
        )
        assert a.accept(v) == (i == 4)
        assert not a.accept(dict(v, candidates=[dict(c, employee="ops-9")]))
        assert a.accept(dict(v, candidates=[]))


def test_no_alert_no_pipeline_attribution_and_misses_count():
    def row(i, gold, author, scores, names):
        methods = {k: dict(score=s) for k, s in zip(METHODS, scores, strict=True)}
        methods["morpheus"]["candidates"] = [dict(employee=n) for n in names]
        return dict(org="o", user="u", day=i, gold=gold, author=author, methods=methods)

    rows = [
        row(1, 1, "e", [0.1, 0.9, 0.9], ["e"]),
        row(2, 1, "f", [0.8, 0.8, 0.8], ["x", "f"]),
        row(3, 0, None, [0.3, 0.9, 0.1], []),
        row(4, 1, None, [0.9, 0.9, 0.9], []),
    ]
    counts = pipeline_counts(rows)["methods"]
    for method in ("sequential", "rlm"):
        assert set(counts[method]) == {
            "days",
            "positives",
            "alerts",
            "hits",
            "false_alerts",
            "misses",
        }
    assert counts["sequential"]["hits"] == 2
    assert counts["rlm"]["hits"] == 3 and counts["rlm"]["false_alerts"] == 1
    assert counts["morpheus"]["joint_top3"] == 1 and counts["morpheus"]["eligible"] == 2
    with pytest.raises(ValueError):
        pipeline_counts(rows + rows[:1])


def test_reference_reminder_uses_only_visible_result_refs_before_and_after_query():
    from .gateway import reference_syntax

    db, w = make_case(5)
    inv = TaggedInvestigation(db, w)
    for _ in range(2):
        _, data = inv.messages()
        hint = reference_syntax(data)
        assert '["1.3","1.5","1.7","1.9"]' in hint
        assert (
            "1.6" not in hint and "ops-8" not in hint and "template/filing" not in hint
        )
        if not inv.history:
            inv.record([dict(tool="get_version_history", ref="1.6")])


def test_call_alias_requires_a_unique_paired_result_and_does_not_expose_other_edits():
    db, w = make_case(5)
    q = dict(tool="get_version_history", ref="1.6")
    inv = TaggedInvestigation(db, w)
    inv.record([q])
    assert inv.coverage()[0]["query"]["ref"] == "1.7"
    assert inv.disclosed == {("1.7", db.edits[0]["ref"]): "ops-8"}
    inv.events["1.20"] = dict(inv.events["1.7"], ref="1.20")
    assert not inv.valid_request(q)
    db, w = make_case(5)
    del w[0]["tasks"][0]["events"][6]["args"]["data"]["revision"]
    inv = TaggedInvestigation(db, w)
    inv.record([q])
    assert not inv.disclosed


@pytest.mark.parametrize(
    "data, field, value, expected",
    [
        (
            {"status": "deferred", "reason": "retention_hold"},
            "disposition",
            "hold",
            True,
        ),
        (
            {"status": "deferred", "reason": "card_unavailable"},
            "available",
            False,
            True,
        ),
        ({"status": "deferred", "reason": "card_unavailable"}, "available", 0, False),
        ({"status": "deferred", "reason": "other"}, "available", False, False),
        (
            {"status": "filed", "receipt": {"entries": [{"id": "x"}, {"id": "y"}]}},
            "record_ids",
            ["x", "y"],
            True,
        ),
        (
            {"status": "filed", "receipt": {"entries": [{"id": "x"}, {"id": "y"}]}},
            "record_ids",
            ["x"],
            False,
        ),
        ({"status": "filed", "recipient": "a"}, "recipient", "a", True),
        ({"status": "rejected", "recipient": "a"}, "recipient", "a", False),
    ],
)
def test_source_value_requires_an_observed_result_for_that_field(
    data, field, value, expected
):
    from .tagged import records_value

    assert records_value({"args": {"data": data}}, field, value) is expected


def test_resume_budget_is_cumulative_and_cannot_change_original_log(tmp_path):
    from .validate_tagged import allowance

    (tmp_path / "plan.json").write_text("{}")
    log = tmp_path / "requests.jsonl"
    log.write_text('{"first":1}\n')
    with pytest.raises(ValueError):
        allowance(tmp_path, 100, 10, False)
    assert allowance(tmp_path, 100, 10, True) == 110
    assert allowance(tmp_path, 100, 10, True) == 110
    log.write_text('{"first":1}\n{"second":2}\n')
    assert allowance(tmp_path, 100, 30, True) == 130
    assert allowance(tmp_path, 100, 0, False) == 130
    log.write_text('{"first":9}\n{"second":2}\n')
    with pytest.raises(ValueError):
        allowance(tmp_path, 100, 0, False)
