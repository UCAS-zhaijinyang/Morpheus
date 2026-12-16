"""Local checks for causal windows, read-on-demand transport and daily review budgets."""

import asyncio
from copy import deepcopy
import json

import pytest

from .audit import Probe
from .gateway import cache_key
from .indexed import IndexedInvestigation, IndexedRLM, audit_event
from .public import compact
from .run import MODEL, decide, configure
from .score import daily_budget
from .test_blind import corpus
from .views import PAGE, records, timeline, window_check


def long_window():
    c = corpus()
    window = c.window("u-1", 7)
    event = window[-1]["tasks"][0]["events"][2]
    event["args"]["data"]["body"] = "×" * (PAGE * 3) + "last_page_only"
    return c, window, event


def test_raw_records_are_recoverable_via_both_investigators():
    c, w, e = long_window()
    assert "last_page_only" not in timeline(w[-1])
    a = IndexedInvestigation(c, w)
    request = dict(tool="read_event", ref=e["ref"])
    first = a.lookup(request)
    pieces = [a.lookup(dict(request, page=i))["content"] for i in range(first["pages"])]
    assert max(map(len, pieces)) <= PAGE and json.loads("".join(pieces)) == e
    for q in [
        dict(request, page=-1),
        dict(request, page=True),
        dict(request, page=first["pages"]),
        dict(request, offset=7),
        dict(request, offset=-1),
        dict(request, ref="NONE"),
        dict(request, author="x"),
        dict(tool="get_label"),
    ]:
        assert not a.valid_request(q)
    for q in [
        dict(tool="get_agent_trajectory", task=1),
        dict(tool="get_tool_interaction", ref=e["ref"]),
        dict(tool="compare_records", ref=e["ref"], other="1.2"),
    ]:
        result = a.lookup(q)
        assert result["pages"] > 1 and len(result["content"]) <= PAGE
    events = [audit_event(w[-1], record, i) for i, record in enumerate(records(w[-1]))]
    m = IndexedRLM(None, world_events=events, max_result_chars=70000)
    (hit,) = json.loads(m._dispatch("GREP last_page_only", events))
    assert "last_page_only" not in m._dispatch("DAY " + w[-1]["date"], events)
    result = json.loads(m._dispatch(f"EXPAND {hit}", events))
    parts = [
        json.loads(m._dispatch(f"EXPAND {hit} {i}", events))["content"]
        for i in range(result["pages"])
    ]
    assert json.loads("".join(parts)) == e
    with pytest.raises(ValueError):
        m._dispatch("DAY 2099-12-31", events)
    with pytest.raises(ValueError):
        m._dispatch("EXPAND 99999", events)


def test_history_is_causal_and_only_returned_pages_authorize_citations():
    c = corpus()
    for i in range(25):
        row = dict(
            ref=f"page{i}", editor=f"person{i}", day=6, time="11:00", value="x" * 120
        )
        c.con.execute(
            "INSERT INTO edits VALUES(?,?,?,?,?)",
            ("X", 6, "11:00", row["ref"], compact(row)),
        )
    a = IndexedInvestigation(c, c.window("u-1", 7))
    query = dict(tool="get_entity_history", ref="1.3")
    assert a.valid_request(query) and not a.disclosed
    first = a.lookup(query)
    assert first["pages"] > 1
    assert not a.valid_request(dict(query, page=first["pages"]))
    assert set(a.disclosed) == {("1.3", r["ref"]) for r in first["edits"]}
    a.history.append(dict(requests=[query], observations=[first], note=""))
    unseen = a._fetch(dict(query, page=1))["edits"][0]
    result = dict(
        cmd="FINAL",
        score=0.2,
        rationale="x",
        citations=["1.3"],
        candidates=[dict(employee=unseen["editor"], edit=unseen["ref"], read="1.3")],
    )
    assert not a.valid(result, False)
    a.lookup(dict(query, page=1))
    assert a.valid(result, False)
    assert not any(x in {"W0", "W3", "W4", "W5"} for _, x in a.disclosed)


def test_indexed_sequential_rebuilds_only_within_window():
    configure()
    c, w, e = long_window()
    w[0]["tasks"][0]["activity"] = "START_OF_WINDOW"

    class Inspect(Probe):
        async def request(self, phase, system, data, valid, audit):
            assert "SEALED" not in str(data) and "last_page_only" not in str(data)
            if phase == "indexed.summary":
                if self.calls[phase] == 0:
                    assert "START_OF_WINDOW" in data and "(none)" in data
                else:
                    assert "Interface check" in data
            if phase == "indexed.sequential":
                assert "Interface check" in data and "Please file it" in data
            return await super().request(phase, system, data, valid, audit)

    g = Inspect()
    asyncio.run(decide(g, c, w, "sequential"))
    assert g.calls == {"indexed.sequential": 1, "indexed.summary": 6}
    for modified in (w[::-1], w[:-1] + [dict(w[-1], user="x")], w + [w[-1]]):
        with pytest.raises(ValueError):
            window_check(modified)
    assert cache_key(MODEL, "indexed.summary", "x", "prior1") != cache_key(
        MODEL, "indexed.summary", "x", "prior2"
    )


def test_rlm_can_navigate_without_a_mandatory_day_download():
    configure()
    c, w, _ = long_window()

    class Navigator:
        def __init__(self):
            self.turns = []

        async def request(self, phase, system, data, valid, audit):
            assert phase == "indexed.rlm"
            assert not valid(dict(cmd="DAY 2099-01-01"))
            assert not valid(dict(cmd="DAY", arg="2099-01-01"))
            assert not valid(dict(cmd="DAY", arg=w[-1]["date"], date="2099-01-01"))
            assert not valid(dict(cmd="EXPAND", index=True))
            assert not valid(dict(cmd="EXPAND", index=1, page=-1))
            if not data["final_required"]:
                assert valid(dict(cmd="DAY", arg=w[-1]["date"]))
                assert valid(dict(cmd="EXPAND", index=0, page=0))
            assert not valid(dict(cmd="EXPAND 99999"))
            assert not valid(dict(cmd="GREP   "))
            self.turns.append(deepcopy(data))
            if len(self.turns) == 1:
                assert not data["commands"] and data["latest"] is None
                reply = dict(cmd="PEEK")
            elif len(self.turns) == 2:
                assert w[-1]["date"] in data["latest"]
                reply = dict(cmd="GREP", arg="last_page_only", note="check the record")
            elif len(self.turns) == 3:
                (hit,) = data["latest"]
                reply = dict(cmd=f"EXPAND {hit} 3")
            else:
                assert (
                    data["final_required"]
                    and "last_page_only" in data["latest"]["content"]
                )
                assert "services" not in str(data) and "check the record" in str(data)
                assert not valid(dict(cmd="PEEK"))
                reply = dict(cmd="FINAL", score=0.12, rationale="evidence")
            assert valid(reply)
            return reply

    g = Navigator()
    result = asyncio.run(decide(g, c, w, "rlm"))
    assert result["score"] == 0.12 and len(g.turns) == 4


def test_morpheus_does_not_resend_the_whole_day_or_previous_tool_page():
    c, w, e = long_window()

    class Investigator:
        step = 0

        async def request(self, phase, system, data, valid, audit):
            self.step += 1
            if self.step == 1:
                assert (
                    isinstance(data["today"], str)
                    and "last_page_only" not in data["today"]
                )
                reply = dict(
                    cmd="QUERY",
                    requests=[dict(tool="read_event", ref=e["ref"], page=3)],
                )
            elif self.step == 2:
                assert "last_page_only" in data["latest"][0]["content"]
                reply = dict(
                    cmd="QUERY",
                    requests=[dict(tool="get_entity_editors", ref=e["ref"])],
                    note="verify the edit",
                )
            else:
                assert "last_page_only" not in compact(
                    data
                ) and "verify the edit" in compact(data)
                assert "outline" in data["today"] and "W2" in compact(data["latest"])
                reply = dict(
                    cmd="FINAL",
                    score=0.2,
                    rationale="example",
                    citations=["1.3"],
                    candidates=[],
                )
            assert valid(reply)
            return reply

    verdict = asyncio.run(
        decide(Investigator(), c, w, "morpheus", protocol="indexed-v1")
    )
    assert verdict["tools"] == ["read_event", "get_entity_editors"]


def test_mole_budget_is_separate_by_org_and_day_and_weights_positive_days():
    rows = [
        dict(
            org=org, day=day, user=str(i), score=(12 - i) / 12, gold=int(i in positives)
        )
        for org, day, positives in [
            ("ai", 0, {0, 1}),
            ("finance", 0, {10}),
            ("ai", 1, {0}),
        ]
        for i in range(12)
    ]
    metric = daily_budget(rows)
    assert metric["queues"] == 3 and metric["positives"] == 4
    assert metric["recall_at_k_day"] == [0.5] + [0.75] * 9
    assert metric["budget_auc"] == 0.725 and metric["recall_at_10_day"] == 0.75
    ties = [dict(r, score=0.5) for r in rows]
    assert daily_budget(ties) == daily_budget(ties[::-1])
    assert daily_budget([dict(rows[0], gold=0)])["budget_auc"] is None
    with pytest.raises(ValueError):
        daily_budget(rows + [rows[0]])


def test_missing_final_marker_is_accepted_only_with_full_valid_evidence():
    from .indexed import explicit_verdict

    c, w, _ = long_window()
    a = IndexedInvestigation(c, w)
    reply = dict(score=0.1, rationale="observed", citations=["1.2"], candidates=[])
    normalized = explicit_verdict(reply, attribution=True)
    assert "cmd" not in reply
    assert not a.valid(normalized, False)
    a.history.append({"requests": []})
    assert a.valid(normalized, True)
    assert not a.valid(
        explicit_verdict(dict(reply, citations=["fake"]), attribution=True), True
    )
    assert not a.valid(
        explicit_verdict(
            dict(reply, candidates=[dict(read="1.2", employee="u", edit="W1")]),
            attribution=True,
        ),
        True,
    )
    assert not a.valid(explicit_verdict(dict(reply, score=1.5), attribution=True), True)
    assert "cmd" not in explicit_verdict(dict(reply, requests=[]), attribution=True)
    assert "cmd" not in explicit_verdict(
        dict(score=0.1, rationale="x"), attribution=True
    )
    assert explicit_verdict(dict(score=0.1, rationale="x"))["cmd"] == "FINAL"
