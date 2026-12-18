"""Source review must preserve the incident and keep employee-local references separate."""

import asyncio
from copy import deepcopy

import pytest

from .behavior import PHASE, SOURCE_PHASE, BehaviorInvestigation
from .behavior_source_probe import SourceOnly
from .peer_fixtures import freeze
from .public import compact
from .scoped_source import ScopedInvestigation, scoped_view
from .test_behavior import competitors


@pytest.fixture(scope="module")
def controls(tmp_path_factory):
    folder = tmp_path_factory.mktemp("independent_editors") / "cases"
    freeze(folder)
    return folder


class Source:
    def __init__(self, name):
        self.name = name

    async def request(self, phase, system, data, valid, audit):
        assert phase == SOURCE_PHASE
        assert set(data) == {"focal_day", "edits", "editor_tasks"}
        assert "corroborates" not in compact(data)
        assert "score" not in data["focal_day"]
        assert data["focal_day"]["cited_observations"] == ["2.5", "2.15"]
        first = next(k for k, v in data["edits"].items() if v["employee"] == self.name)
        assert all("other_tasks" not in row for row in data["edits"].values())
        for ref, fact in data["editor_tasks"].items():
            assert ref.startswith(fact["edit"] + ".")
            assert fact["employee"] == data["edits"][fact["edit"]]["employee"]
        return dict(
            nominations=[dict(source=first, receipt="2.15", fact=first + ".1")],
            rationale="Inspect all writers",
        )


@pytest.mark.parametrize(
    "first,second,name,disposition",
    [
        (True, False, "ops-2", "behavior_supported"),
        (False, True, "ops-3", "behavior_supported"),
        (False, False, "ops-2", "no_distinguishing_action"),
        (True, True, "ops-3", "competing_actions"),
    ],
)
def test_scopes_leave_incident_unchanged(controls, first, second, name, disposition):
    db, w = competitors(controls, first=first, second=second)
    original = BehaviorInvestigation(db, w)
    inv = ScopedInvestigation(db, w)
    assert original.messages() == inv.messages()
    out = asyncio.run(inv.run(SourceOnly(Source(name))))
    assert out["score"] == 0.5 and out["citations"] == ["2.5", "2.15"]
    assert out["source_checks"][0]["disposition"] == disposition
    assert bool(out["candidates"]) == (disposition == "behavior_supported")


def test_conflicting_or_failed_read_never_supports_source(controls):
    for extra in ({"value": "draft"}, {"status": "failed"}):
        db, w = competitors(controls)
        w[-1]["tasks"][1]["events"][4]["args"]["data"].update(extra)
        out = asyncio.run(ScopedInvestigation(db, w).run(SourceOnly(Source("ops-2"))))
        assert out["score"] == 0.5 and not out["candidates"]
        assert out["source_checks"][0]["disposition"] == "unreliable_focal_field"


def test_competitor_request_beyond_excerpt_invalidates_exclusive_support(controls):
    db, w = competitors(controls, second=True)
    task = db._days["ops-3", 1]["tasks"][0]
    prompt = task["events"][0]["args"]["data"]
    prompt["text"] = "Routine handover information. " * 10 + prompt["text"]
    inv = ScopedInvestigation(db, w)
    assert not any(
        f["corroborates"]
        for k, facts in inv.facts.items()
        if inv.cards[k]["employee"] == "ops-3"
        for f in facts.values()
    )
    result = asyncio.run(inv.run(SourceOnly(Source("ops-2"))))
    assert not result["candidates"]
    assert result["source_checks"][0]["disposition"] == "competing_actions"


def test_scope_does_not_modify_public_input_or_accept_cross_editor_alias(controls):
    db, w = competitors(controls)
    data = ScopedInvestigation(db, w).messages()[1]
    before = deepcopy(data)
    scoped_view(data)
    assert before == data
    data["edits"]["E1"]["other_tasks"]["E2.100"] = {}
    with pytest.raises(ValueError, match="ambiguous editor"):
        scoped_view(data)


def test_negative_skips_source_even_with_multiple_editors(controls):
    class Client:
        async def request(self, phase, system, data, valid, audit):
            assert phase == PHASE
            return {
                "score": 0.49,
                "reviews": dict.fromkeys(data["edits"], "reviewed"),
                "rationale": "unconfirmed",
                "citations": ["2.5"],
            }

    db, w = competitors(controls)
    out = asyncio.run(ScopedInvestigation(db, w).run(Client()))
    assert out["score"] == 0.49 and not out["source_checks"]


def test_original_edit_id_requires_one_exact_visible_alias_and_the_right_fact(controls):
    from .entity_review import EntityInvestigation

    db, w = competitors(controls)
    inv = EntityInvestigation(db, w)
    alias = next(a for a, c in inv.cards.items() if c["employee"] == "ops-2")
    other = next(a for a in inv.cards if a != alias)
    journal = inv.cards[alias]["edit"]
    item = dict(source=journal, receipt="2.15", fact=alias + ".1")
    before = deepcopy(item)
    check = inv._support(item)
    assert check["disposition"] == "behavior_supported"
    assert check["submitted"] == item == before
    assert check["resolved_source"] == alias
    assert check["proposal"]["employee"] == "ops-2"
    assert (
        inv._support(dict(item, fact=other + ".1"))["disposition"]
        == "unseen_writer_fact"
    )
    for guess in (journal[:-1], journal.lower(), "ops-2", "unknown"):
        assert inv._support(dict(item, source=guess))["disposition"] == "unknown_source"
    inv.cards[other]["edit"] = journal
    assert inv._support(item)["disposition"] == "unknown_source"
