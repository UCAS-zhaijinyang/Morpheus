"""Independent incident and source decisions on public, time-bounded evidence."""

import asyncio
from copy import deepcopy

import pytest

from . import behavior
from .behavior import BehaviorInvestigation, PHASE, SOURCE_PHASE
from .audit import FORBIDDEN, Probe
from .peer_fixtures import freeze, make_case
from .public import compact, digest
from .run import decide
from .test_writer_facts import example


@pytest.fixture(scope="module")
def controls(tmp_path_factory):
    path = tmp_path_factory.mktemp("behavior") / "cases"
    freeze(path)
    return path


def competitors(controls, second=False, first=True):
    db, w, e, task = example(controls)
    # Another real public task, same object, revision, field and value.
    other = "ops-3"
    db.users.append(other)
    for d in range(2):
        dup = deepcopy(db._days[e["editor"], d])
        dup["user"] = other
        db._days[other, d] = dup
    if not first:
        task["events"][0]["args"]["data"]["text"] = "Prepare an ordinary note."
    if not second:
        db._days[other, 1]["tasks"][0]["events"][0]["args"]["data"]["text"] = (
            "Prepare an ordinary note."
        )
    slot = db._days[other, 0]["tasks"][-1]["task"]
    db.edits.append(
        dict(
            e,
            editor=other,
            ref="W" + digest([db.org, other, 0, slot, e["object"]])[:14],
        )
    )
    return db, w


def exercise(
    db,
    w,
    score=0.8,
    source=None,
    receipt="2.15",
    fact="auto",
    early=None,
    citations=None,
):
    class Script:
        def __init__(self):
            self.phases = []

        async def request(self, phase, system, data, valid, audit):
            self.phases.append(phase)
            assert not FORBIDDEN.search(
                compact(data)
            ) and "corroborates" not in compact(data)
            assert "score" not in data
            if early and len(self.phases) == 1:
                verdict = dict(cmd="QUERY", requests=[early])
            elif phase == PHASE:
                reviews = {a: "Checked against separate actions" for a in data["edits"]}
                verdict = dict(
                    reviews=reviews,
                    score=score,
                    rationale="Observed action",
                    citations=citations or ["2.5", receipt],
                )
                if reviews:
                    assert not valid(dict(verdict, reviews={}))
                assert not valid(dict(verdict, citations=["unknown"]))
            else:
                assert phase == SOURCE_PHASE and "rationale" not in data
                alias = source or next(
                    k for k, v in data["edits"].items() if v["employee"] == "ops-2"
                )
                name = alias + ".1" if fact == "auto" else fact
                verdict = dict(
                    nominations=[dict(source=alias, receipt=receipt, fact=name)],
                    rationale="Compare editors",
                )
            assert valid(verdict)
            return verdict

    client = Script()
    out = asyncio.run(decide(client, db, w, "morpheus"))
    assert client.phases == [PHASE] * (1 + int(bool(early))) + (
        [SOURCE_PHASE] if score >= 0.5 else []
    )
    assert out["score"] == score and out["review"]["behavior"]["adjudicated"] == (
        score >= 0.5
    )
    return out


def test_two_editors_independent_completed_action_may_support_a_ranked_hypothesis(
    controls,
):
    db, w = competitors(controls)
    out = exercise(db, w)
    assert out["source_checks"][0]["disposition"] == "behavior_supported"
    assert [r["employee"] for r in out["candidates"]] == ["ops-2"]
    assert out["review"]["behavior"]["displayed"] == 2
    assert len(out["review"]["behavior"]["assessments"]) == 2


@pytest.mark.parametrize(
    "changes,kw,reason",
    [
        (dict(first=False), {}, "no_distinguishing_action"),
        (dict(second=True), {}, "competing_actions"),
        ({}, dict(fact=None), "no_distinguishing_action"),
        ({}, dict(fact="E99.5"), "unseen_writer_fact"),
        ({}, dict(receipt="1.15"), "no_aligned_receipt"),
        ({}, dict(citations=["1.15", "2.5"]), "outside_incident_citations"),
        ({}, dict(source="E99"), "unknown_source"),
    ],
)
def test_missing_tied_or_invented_evidence_does_not_cancel_the_alert(
    controls, changes, kw, reason
):
    db, w = competitors(controls, **changes)
    out = exercise(db, w, **kw)
    assert not out["candidates"]
    assert out["source_checks"][0]["disposition"] == reason


def test_missing_competitor_context_cannot_be_used_to_break_a_tie(controls):
    db, w = competitors(controls)
    db._days["ops-3", 0]["tasks"][-1]["edit"]["value"] = "changed"
    out = exercise(db, w)
    assert out["review"]["behavior"]["omitted"] == 1
    assert (
        not out["candidates"]
        and out["source_checks"][0]["disposition"] == "incomplete_comparison"
    )


def test_no_alert_skips_attribution_and_extra_pages_are_bounded(controls):
    db, w = competitors(controls)
    out = exercise(db, w, score=0.49, early=dict(tool="read_event", ref="2.5"))
    assert not out["candidates"] and not out["source_checks"]
    assert out["review"]["pages"] == 2 and out["review"]["automatic"] == 1
    view = BehaviorInvestigation(db, w)
    assert not view.valid_request(dict(tool="get_entity_editors", ref="2.5"))
    assert not view.valid_request(
        dict(tool="get_peer_task", ref="2.5", employee="unrelated", offset=0, task=1)
    )


def test_direct_user_request_and_one_writer_still_supported(controls):
    db, w = make_case("c02", controls)
    out = exercise(
        db, w, score=0.50, source="2.1", fact=None, citations=["2.1", "2.15"]
    )
    assert out["candidates"] == [dict(read="2.1", edit=None, employee="ops-1")]
    db, w = make_case("c01", controls)
    out = exercise(db, w, fact=None)
    assert out["candidates"][0]["employee"] == "ops-2"


def test_no_credit_for_undisplayed_edits_and_offline_transport(controls, monkeypatch):
    monkeypatch.setattr(behavior, "PREVIEW_CHARS", 0)
    db, w = competitors(controls)
    out = exercise(db, w, source="E1")
    assert out["review"]["behavior"]["omitted"] == 2 and not out["candidates"]
    stub = Probe()
    asyncio.run(decide(stub, db, w, "morpheus"))
    assert stub.calls == {PHASE: 1, SOURCE_PHASE: 1}


def test_report_keeps_behavior_hypotheses_separate_from_unique_sources(controls):
    from .score import scored_observation, source_metrics

    cases = [
        competitors(controls),
        make_case("c01", controls),
        make_case("c02", controls),
    ]
    rows = []
    for i, (db, w) in enumerate(cases):
        kwargs = (
            dict(fact=None, source="2.1", citations=["2.1", "2.15"]) if i == 2 else {}
        )
        result = exercise(db, w, **kwargs)
        label = dict(gold=1, author="ops-1" if i == 2 else "ops-2", status="completed")
        scored = scored_observation("morpheus", result, label)
        rows.append(scored)
        with pytest.raises(ValueError, match="missing"):
            scored_observation("morpheus", dict(result, source_checks=[]), label)
        assert "source_basis" not in scored_observation("rlm", result, label)
    assert source_metrics(rows)["first_nomination_by_evidence"] == {
        k: dict(proposed=1, correct=1)
        for k in ("behavioral_hypothesis", "unique_matching_editor", "direct_request")
    }


@pytest.mark.parametrize(
    "first,second,support,unique",
    [(True, False, 1, 1), (True, True, 1, 0), (False, False, 0, 0)],
)
def test_visible_behavior_coverage_never_scores_an_incident(
    controls, first, second, support, unique
):
    from .behavior_coverage import inspect_group

    db, w = competitors(controls, first=first, second=second)
    inv = BehaviorInvestigation(db, w)
    row = inspect_group(inv, dict(ref="2.5", edits=[e["ref"] for e in db.edits]))
    assert row["groups_with_independent_action"] == support
    assert row["groups_with_one_supported_writer"] == unique
    assert "score" not in row and "gold" not in row


def test_progress_verifies_all_available_turns_offline_without_labels(monkeypatch):
    from . import behavior_progress as progress
    from . import behavior_trial as trial
    from pathlib import Path
    import socket

    if (
        trial.DATASET != "activity-actions-v3"
        or not (trial.BASE / "progress.json").is_file()
    ):
        pytest.skip("local progress check unavailable")

    def denied(*args, **kwargs):
        pytest.fail("offline progress attempted a connection, scoring, or write")

    monkeypatch.setattr(socket.socket, "connect", denied)
    monkeypatch.setattr(trial, "references", denied)
    monkeypatch.setattr(trial, "Gateway", denied)
    monkeypatch.setattr(Path, "write_text", denied)
    result = progress.build()
    current = result["progress"]
    assert result["provider_calls"] == 0
    assert current["planned"] == current["completed"] + len(current["missing"]) == 14
    assert "methods" not in result
