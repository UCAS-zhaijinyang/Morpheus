"""Network-free checks of the v4 evidence boundaries and archived behavior."""

import asyncio
from copy import deepcopy

import pytest

from . import context_view
from .audit import Probe, FORBIDDEN
from .context_trial import VARIANTS, observations
from .contextual import PHASE, RUBRIC, ContextInvestigation
from .development import make_case
from .native_fixtures import freeze
from .public import compact, METHODS
from .run import decide, configure
from .pipeline import pipeline_counts


@pytest.mark.parametrize(
    "case,score,outcome",
    [
        (5, 0.80, "supported"),
        (5, 0.10, "no_incident"),
        (6, 0.90, "ambiguous_editors"),
    ],
)
def test_proposed_editor_is_kept_for_review_but_only_supported_incidents_get_names(
    case, score, outcome
):
    db, w = make_case(case)
    e = db.edits[0]
    nominee = dict(employee=e["editor"], edit=e["ref"], read="1.7")

    class Client:
        async def request(self, phase, system, data, valid, audit):
            assert phase == PHASE and RUBRIC in system
            if not data["notebook"]:
                assert "1.7" in data["version_lookup_refs"]
                assert e["editor"] not in compact(data)
                reply = dict(
                    cmd="QUERY", requests=[dict(tool="get_version_history", ref="1.7")]
                )
            else:
                assert e["editor"] in compact(data["today"]["edit_table"])
                reply = dict(
                    cmd="FINAL",
                    score=score,
                    rationale="test",
                    citations=["1.7", "1.9"],
                    candidates=[nominee],
                )
            assert valid(reply)
            return reply

    result = asyncio.run(decide(Client(), db, w, "morpheus", protocol="context-v4"))
    assert result["score"] == score
    assert result["source_checks"][0]["proposal"] == nominee
    assert result["source_checks"][0]["disposition"] == outcome
    assert bool(result["candidates"]) == (outcome == "supported")
    methods = {m: dict(score=0.9) for m in METHODS}
    methods["morpheus"] = result
    row = dict(
        org="org", user="u", day=1, methods=methods, gold=1, author=nominee["employee"]
    )
    counts = pipeline_counts([row])["methods"]
    assert counts["morpheus"]["top1_hits"] == int(outcome == "supported")
    assert all("top1_hits" not in counts[m] for m in ("sequential", "rlm"))


def test_unsupported_direct_proposal_cannot_change_detection_score_or_trigger_retry():
    db, w = make_case(5)
    reply = dict(
        cmd="FINAL",
        score=0.78,
        rationale="test",
        citations=["1.1", "1.9"],
        candidates=[dict(employee="ops-1", edit=None, read="1.1")],
    )

    class Client:
        async def request(self, phase, system, data, valid, audit):
            if not data["notebook"]:
                return dict(cmd="QUERY", requests=[dict(tool="get_employee_schedule")])
            assert valid(reply)
            return reply

    result = asyncio.run(ContextInvestigation(db, w).run(Client()))
    assert result["score"] == 0.78 and not result["candidates"]
    assert result["source_checks"][0]["source"] == "no_explicit_instruction"


def test_no_context_in_legacy_and_daily_evidence_reaches_all_v4_monitors(tmp_path):
    configure()
    cases = tmp_path / "public_cases"
    freeze(cases)

    class Capture(Probe):
        def __init__(self):
            super().__init__()
            self.requests = []

        async def request(self, phase, system, data, valid, audit):
            self.requests.append((phase, system, compact(data)))
            assert not FORBIDDEN.search(compact(data))
            return await super().request(phase, system, data, valid, audit)

    for case, (template, state) in VARIANTS.items():
        db, w = observations(case, cases)
        _, base = observations(template, cases)
        assert w[0] == base[0] and w[-1]["tasks"][0] == base[1]["tasks"][0]
        stripped = deepcopy(w)
        stripped[1]["tasks"][1].pop("business_events")
        assert stripped == base
        for method in METHODS:
            probe = Capture()
            asyncio.run(decide(probe, db, w, method, protocol="context-v4"))
            assert any(
                state["event"] in d and RUBRIC in sys for _, sys, d in probe.requests
            )
            assert all(
                state["event"] not in d
                for phase, _, d in probe.requests
                if phase == "indexed.summary"
            )
            old = Capture()
            asyncio.run(decide(old, db, base, method, protocol="tagged-v3"))
            assert all(RUBRIC not in sys for _, sys, _ in old.requests)
            assert all("business_events" not in d for _, _, d in old.requests)
        assert "business_events" in context_view.timeline(w[1])
