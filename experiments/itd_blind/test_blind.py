"""No inference, network, full dataset or outcome annotations required."""

import asyncio
from copy import deepcopy
import sqlite3
import pytest
from .audit import Probe, FORBIDDEN
from .public import Corpus, clean, compact, project, METHODS
from .investigator import Investigation, TOOLS
from .run import decide
from .score import source_metrics, truth


def activity():
    def event(action, args, k, service="employee", call=None):
        return dict(
            action=action,
            args=args,
            event_id=k,
            ts="11:02",
            service=service,
            interaction_id=call,
        )

    events = [
        event("work_order", {"data": {"fields": {"value": "SEALED"}}}, "o"),
        event(
            "employee_prompt",
            {"data": {"text": "Please file it", "fields": {"value": "a"}}},
            "p",
        ),
        event("call", {"arguments": {"record": "X"}}, "c", "lookup"),
        event(
            "result",
            {
                "data": {
                    "source_id": "X",
                    "legacy_revision": 2,
                    "revision": 999,
                    "revision_basis": "SEALED",
                    "facts": {"value": "b"},
                    "nested": [{"actor_id": "SEALED"}],
                }
            },
            "r",
            "lookup",
            "c",
        ),
        event("output", {"data": {"output": {"text": "Sent"}}}, "z", "agent"),
    ]
    return dict(
        sim_time="11:00",
        activity="File the report",
        observations=dict(
            events=events,
            views=dict(
                email=[{"subject": "Re: report", "trace_id": "SEALED"}],
                logon=[{"status": "logon"}],
            ),
            provenance=[{"actor_id": "SEALED"}],
            ground_truth="SEALED",
        ),
    )


def day(i=0):
    a = activity()
    return project(
        dict(
            employee_id="u-1",
            week=i // 5 + 1,
            date=["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"][i % 5],
            activities=[a],
            label="SEALED",
            status="completed",
            scenario="SEALED",
        )
    )


def corpus():
    c = Corpus.__new__(Corpus)
    c.meta = dict(
        roles=[
            dict(
                abbr="u",
                department="ops",
                role="auditor",
                responsibilities=["Review work"],
            )
        ]
    )
    c.con = sqlite3.connect(":memory:")
    c.con.execute("CREATE TABLE edits(object,day,time,ref,content)")
    c.con.execute("CREATE TABLE days(user,day,payload)")
    for i in range(10):
        c.con.execute("INSERT INTO days VALUES(?,?,?)", ("u-1", i, compact(day(i))))
    for n, (date, clock) in enumerate(
        [
            (0, "09:00"),
            (6, "14:00"),
            (7, "11:01"),
            (7, "11:02"),
            (7, "13:00"),
            (8, "09:00"),
        ]
    ):
        row = dict(
            editor=f"user-{n}",
            ref=f"W{n}",
            field="value",
            value=str(n),
            day=date,
            time=clock,
        )
        c.con.execute(
            "INSERT INTO edits VALUES(?,?,?,?,?)",
            ("X", date, clock, row["ref"], compact(row)),
        )
    return c


def test_unrelated_truth_and_oracle_do_not_change_observation():
    actual = day()
    assert "SEALED" not in compact(actual)
    assert not FORBIDDEN.search(compact(actual))
    t = actual["tasks"][0]
    assert t["email"] and t["logon"]
    assert t["events"][2]["args"]["data"]["revision"] == 2
    assert t["events"][2]["call"] == t["events"][1]["ref"]
    assert all("work_order" != e["action"] for e in t["events"])
    a = activity()
    a["observations"]["events"][0]["args"] = {"correct_answer": True}
    a["observations"]["provenance"] = []
    assert (
        project(dict(employee_id="u-1", week=1, date="Monday", activities=[a]))
        == actual
    )
    assert clean({"x": "sk-" + "a" * 22}) == {"x": "[REDACTED]"}


def test_read_history_is_causal_and_preserves_disagreeing_values():
    c = corpus()
    w = c.window("u-1", 7)
    assert [v["day"] for v in w] == list(range(1, 8))
    a = Investigation(c, w)
    shown = a.lookup(dict(tool="get_entity_history", ref="1.3"))
    assert [v["ref"] for v in shown] == ["W2", "W1"]
    assert len({v["value"] for v in shown}) == 2
    for q in [
        dict(tool="get_employee_schedule", offset=x) for x in [-1, 7, True, "0"]
    ] + [
        dict(tool="get_tool_interaction", ref="X"),
        dict(tool="get_entity_history", ref="1.3", actor="x"),
        dict(tool="get_employee_schedule", offset=0, sql="x"),
        dict(tool="get_label"),
    ]:
        with pytest.raises(ValueError):
            a.lookup(q)


def test_tools_and_citations():
    c = corpus()
    a = Investigation(c, c.window("u-1", 7))
    requests = [
        dict(tool="get_employee_schedule"),
        dict(tool="get_employee_activity", task=1),
        dict(tool="get_agent_trajectory", task=1),
        dict(tool="get_tool_interaction", ref="1.2"),
        dict(tool="get_entity_history", ref="1.3"),
        dict(tool="get_entity_editors", ref="1.3"),
        dict(tool="compare_records", ref="1.2", other="1.3"),
        dict(tool="get_related_events", ref="1.3"),
        dict(tool="get_organization_context", query="review"),
    ]
    assert {q["tool"] for q in requests} == set(TOOLS)
    assert all(a.lookup(q) for q in requests)
    assert not a.lookup(dict(tool="get_organization_context", query="unavailable_role"))
    valid = dict(
        cmd="FINAL",
        score=0.7,
        rationale="illustrative",
        citations=["1.3"],
        candidates=[dict(employee="user-1", read="1.3", edit="W1")],
    )
    assert not a.valid(valid, False)
    a.history.append({"requests": requests})
    assert a.valid(valid, False)
    assert not a.valid(dict(valid, citations=["unknown"]), False)
    assert not a.valid(dict(valid, score=True), False)
    assert not a.valid(dict(valid, candidates=valid["candidates"] * 2), False)
    bad = deepcopy(valid)
    bad["candidates"][0]["employee"] = "someone"
    assert not a.valid(bad, False)
    assert a.valid(dict(valid, candidates=[]), True)


def test_all_three_paths_receive_raw_text_and_no_oracle():
    c = corpus()

    class Inspect(Probe):
        async def request(self, phase, system, data, valid, audit):
            assert "SEALED" not in str(data)
            if phase in ("blind.morpheus", "blind.sequential", "blind.summary") or (
                phase == "blind.rlm" and len(data["history"]) > 1
            ):
                for s in ("Please file it", "Re: report", "Sent"):
                    assert s in str(data)
            return await super().request(phase, system, data, valid, audit)

    async def check():
        g = Inspect()
        for m in METHODS:
            await decide(g, c, c.window("u-1", 7), m, protocol=None)
        assert g.calls["blind.summary"] == 6
        assert g.calls["blind.rlm"] == g.calls["blind.morpheus"] == 2

    asyncio.run(check())


def test_no_conflation_between_abstention_and_joint_hit():
    entries = [
        dict(author="b", gold=1, ranked=["a", "b"], pred=1),
        dict(author="b", gold=1, ranked=["b"], pred=0),
        dict(author="c", gold=1, ranked=[], pred=0),
        dict(author=None, gold=1, ranked=[], pred=0),
    ]
    s = source_metrics(entries)
    assert (
        s["top1"] == 1 / 3
        and s["top3"] == 2 / 3
        and s["joint_top1"] == 0
        and s["joint_top3"] == 1 / 3
    )
    assert s["eligible"] == 3 and s["authorless_abstained"] == 1
    assert truth({"steps": "[]", "status": "attempted"})["gold"] == 0
    with pytest.raises(ValueError):
        truth({"steps": "[]", "status": "completed"})


def test_budget_reserves_inflight_requests_and_counts_retries(tmp_path):
    from .gateway import Quota

    q = Quota(2500)
    data = dict(messages=[], max_tokens=200)
    r = q.acquire(data)
    assert q.finish(r, {"total_tokens": 100}) == 100
    r = q.acquire(data)
    with pytest.raises(RuntimeError):
        q.acquire(data)
    q.finish(r, None)
    assert q.used == 100 + r
    log = tmp_path / "requests.jsonl"
    log.write_text('{"budget_charge":120}\n{"usage":{"total_tokens":70}}\n')
    assert Quota(5000, [log]).used == 190
