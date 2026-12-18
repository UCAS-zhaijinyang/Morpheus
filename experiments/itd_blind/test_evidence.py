"""Pure controller tests. No dataset, inference, scoring loop, network, or replay."""

from copy import deepcopy
from unittest.mock import Mock

import pytest

from .evidence import EvidenceInvestigation, MAX_PAGES, PHASE, PROTOCOL
from .public import compact
from .test_blind import corpus
from .views import PAGE

HISTORY = dict(tool="get_entity_history", ref="1.3")


def fixture(extra=0, width=145):
    c = corpus()  # In-memory fixture only.
    for index in range(extra):
        edit = dict(
            ref=f"E{index:03}",
            editor=f"staff-{index}",
            day=6,
            time="10:05",
            object="X",
            revision=index + 1,
            component="record",
            field="title",
            value=str(index) + "v" * width,
        )
        c.con.execute(
            "INSERT INTO edits VALUES(?,?,?,?,?)",
            ("X", 6, "10:05", edit["ref"], compact(edit)),
        )
    return c, c.window("u-1", 7)


def verdict(ref="1.3", edit="W2", editor="user-2"):
    return dict(
        cmd="FINAL",
        score=0.2,
        rationale="unit fixture",
        citations=[ref],
        candidates=[dict(employee=editor, read=ref, edit=edit)],
    )


def test_default_protocol_has_its_own_cache_and_keeps_archives():
    from .run import config, INDEXED_V1

    c, w = fixture()
    c.org = "test"
    assert config(c, True)["protocol"] == "behavior-v6"
    assert config(c, True, "peer-v5")["protocol"] == "peer-v5"
    assert config(c, True, "context-v4")["protocol"] == "context-v4"
    assert config(c, True, "tagged-v3")["protocol"] == "tagged-v3"
    assert config(c, True, PROTOCOL)["protocol"] == PROTOCOL == "indexed-v2"
    assert config(c, True, INDEXED_V1)["protocol"] == "indexed-v1"
    assert "protocol" not in config(c, True, None)
    assert PHASE != "indexed.morpheus"
    with pytest.raises(ValueError):
        EvidenceInvestigation(c, w[:-1] + [dict(w[-1], user="outsider")])


def test_validation_caches_reads_without_disclosing_and_repeat_only_forces_final():
    c, w = fixture()
    c.history = Mock(wraps=c.history)
    a = EvidenceInvestigation(c, w)
    for _ in range(3):
        assert a.valid_request(HISTORY)
    assert not a.history and not a.disclosed and not a.coverage()
    assert not a.accept(verdict())
    a.record([HISTORY, dict(HISTORY, page=0)])
    assert a.duplicates == 1 and a.pages_used == 1
    assert set(a.disclosed) == {("1.3", "W2"), ("1.3", "W1")}
    a.record([dict(HISTORY, page=0)])
    assert a.stop == "no_new_evidence" and a.duplicates == 2 and a.pages_used == 1
    assert c.history.call_count == 1
    system, data = a.messages()
    assert "tools" not in data and data["final_required"] and "QUERY" not in system
    assert not a.accept(dict(cmd="QUERY", requests=[HISTORY]))
    assert a.accept(verdict())
    assert not a.accept(dict(verdict(), citations=["1.2"]))
    assert not a.accept(verdict(editor="other"))
    assert not a.accept(verdict(ref="1.2"))
    assert not a.accept(dict(verdict(), requests=[HISTORY]))
    assert a.accept(dict(verdict(), candidates=[]))
    assert not a.accept(verdict(ref="1.3", editor="u-1", edit=None))
    assert a.accept(verdict(ref="1.1", editor="u-1", edit=None))


def test_paging_keeps_all_eligible_records_and_skips_none_when_they_fit():
    c, w = fixture(22)
    a = EvidenceInvestigation(c, w)
    a.record([HISTORY])
    (coverage,) = a.coverage()
    assert 1 < coverage["pages"] <= MAX_PAGES and coverage["unread"] == 0
    assert coverage["delivered"] == list(range(coverage["pages"]))
    assert a.automatic == coverage["pages"] - 1 and a.pages_used == coverage["pages"]
    assert a.accept(verdict(edit="E021", editor="staff-21"))
    assert len(a.edit_table()["rows"]) == 24
    assert {key[1] for key in a.disclosed}.isdisjoint({"W0", "W3", "W4", "W5"})
    assert not a.valid_request(dict(HISTORY, page=coverage["pages"]))
    assert not a.valid_request(dict(HISTORY, page=False))
    assert not a.valid_request(dict(HISTORY, actor="someone"))
    assert not a.valid_request(dict(tool="get_label"))
    assert not a.valid_request(dict(tool="get_employee_schedule", offset=False))
    assert not a.valid_request(dict(tool="read_event", ref="1.2", offset=7))
    assert "SEALED" not in compact(a.messages())


def test_page_budget_and_fair_distribution_exclude_undelivered_records():
    c, w = fixture(72, 350)
    events = w[-1]["tasks"][0]["events"]
    events.append(dict(deepcopy(events[2]), ref="1.5"))
    a = EvidenceInvestigation(c, w)
    a.record([HISTORY, dict(HISTORY, ref="1.5")])
    assert a.stop == "page_budget" and a.pages_used == MAX_PAGES
    one, two = a.coverage()
    assert one["unread"] > 0 and two["unread"] > 0
    assert abs(len(one["delivered"]) - len(two["delivered"])) <= 1
    assert all(row[0] == ["1.3", "1.5"] for row in a.edit_table()["rows"][:3])
    assert not a.accept(verdict(edit="E071", editor="staff-71"))
    assert "staff-71" not in compact(a.messages())
    assert "tools" not in a.messages()[1]
    assert not a.accept(dict(cmd="QUERY", requests=[HISTORY]))
    assert not a.valid_request(dict(HISTORY, page=-1))
    with pytest.raises(ValueError):
        a.record([dict(HISTORY, page=0)])


def test_page_selection_and_duplicate_aliases_share_only_one_local_read():
    c, w = fixture()
    w[-1]["tasks"][0]["events"][2]["args"]["data"]["body"] = "x" * (PAGE * 2) + "tail"
    a = EvidenceInvestigation(c, w)
    a._raw = Mock(wraps=a._raw)
    req = dict(tool="read_event", ref="1.3")
    a.record([req, dict(req, offset=0, page=0), dict(req, page=1)])
    assert a.pages_used == 2 and a.duplicates == 1 and a._raw.call_count == 1
    assert a.coverage()[0]["unread"] == 1
    a.record([dict(req, page=2), dict(req, page=1)])
    assert a._raw.call_count == 1 and a.duplicates == 2
    assert "tail" in a.messages()[1]["latest"][0]["content"]
    a.record(
        [
            dict(tool="get_tool_interaction", ref="1.3"),
            dict(tool="get_tool_interaction", ref="1.2"),
        ]
    )
    assert a._raw.call_count == 2 and a.duplicates == 3
    assert a.stop == "round_budget" and "tools" not in a.messages()[1]


def test_context_retains_observed_request_call_receipt_and_contradictory_edits():
    c, w = fixture()
    t = w[-1]["tasks"][0]
    t["events"] += [
        dict(
            ref="1.5",
            service="filing",
            action="call",
            time="11:05",
            args={"arguments": {"value": "y"}},
        ),
        dict(
            ref="1.6",
            call="1.5",
            service="filing",
            action="result",
            time="11:06",
            args={"data": {"receipt": {"value": "y"}, "status": "filed"}},
        ),
    ]
    a = EvidenceInvestigation(c, w)
    a.record([HISTORY])
    a.record([dict(tool="get_employee_schedule")], note="check receipt")
    message = a.messages()[1]
    selected = message["today"]["tasks"][0]["observations"]
    assert [x.split()[0] for x in selected] == [e["ref"] for e in t["events"]]
    assert "Please file it" in selected[0] and "receipt" in selected[-1]
    assert {r[-1] for r in message["today"]["edit_table"]["rows"]} == {"1", "2"}
    assert "check receipt" in compact(message)
    assert "SEALED" not in compact(message)


def test_metadata_only_never_grants_implicit_value_access_or_read_links():
    c, w = fixture(2)
    events = w[-1]["tasks"][0]["events"]
    events.append(dict(deepcopy(events[2]), ref="1.5"))
    a = EvidenceInvestigation(c, w)
    a.record([dict(HISTORY, tool="get_entity_editors")])
    table = a.edit_table()
    assert all(
        len(row) == len(table["columns"]) and row[-2:] == [None, None]
        for row in table["rows"]
    )
    assert not a.accept(verdict(ref="1.5"))
    assert a.valid_request(dict(HISTORY, ref="1.5"))
    assert not a.accept(verdict(ref="1.5"))
    assert "vvvv" not in compact(a.edit_table())
    a.record([dict(HISTORY, ref="1.5")])
    assert all(r[0] == ["1.5"] for r in a.edit_table()["rows"] if r[-1] is not None)
    assert a.accept(verdict(ref="1.5"))


def test_malformed_batch_does_not_consume_or_reveal_evidence():
    c, w = fixture()
    a = EvidenceInvestigation(c, w)
    with pytest.raises(ValueError):
        a.record([HISTORY, dict(tool="read_event", ref="missing")])
    assert a.pages_used == 0 and not a.disclosed and not a.coverage()
    a.record(
        [
            dict(tool="compare_records", ref="1.2", other="1.3"),
            dict(tool="compare_records", ref="1.3", other="1.2"),
        ]
    )
    assert a.duplicates == 1 and a.pages_used == 1
    assert not a.disclosed


def test_invalid_tool_reply_cannot_change_later_input_order():
    c, w = fixture()
    left = EvidenceInvestigation(c, w)
    right = EvidenceInvestigation(c, w)
    assert not left.accept(dict(cmd="QUERY", requests=[HISTORY, {"tool": "unknown"}]))
    assert "W2" not in compact(left.messages())
    for a in (left, right):
        a.record([dict(tool="get_employee_schedule"), HISTORY])
    assert compact(left.messages()) == compact(right.messages())


def test_budget_exhaustion_records_skipped_requests_without_disclosing_them():
    c, w = fixture(8, 1000)
    a = EvidenceInvestigation(c, w)
    a.record([HISTORY])
    assert a.pages_used == 8
    a.record([dict(tool="read_event", ref="1.1"), dict(tool="get_employee_schedule")])
    assert a.stop == "page_budget"
    assert a.history[-1]["skipped"] == [dict(tool="get_employee_schedule", page=0)]
    assert all(
        item["query"]["tool"] != "get_employee_schedule" for item in a.coverage()
    )


def test_cancelled_transport_accounts_for_unmetered_request(tmp_path):
    import asyncio
    import json
    from unittest.mock import AsyncMock
    from .gateway import Gateway, Quota
    from .run import usage

    gateway = Gateway.__new__(Gateway)
    gateway.http = Mock(post=AsyncMock(side_effect=asyncio.CancelledError()))
    gateway.endpoint = "unused"
    gateway.model = "fixture"
    gateway.log = tmp_path / "requests.jsonl"
    gateway.quota = Quota(16000)
    gateway.saved = {}
    gateway.locks = {}
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(gateway.request("fixture", "test", {}, lambda _: False, []))
    row = json.loads(gateway.log.read_text())
    assert row["estimated"] and row["error"] == "CancelledError"
    assert gateway.quota.reserved == 0 and gateway.quota.used == row["budget_charge"]
    assert usage(tmp_path)["unmetered_requests"] == 1 and usage(tmp_path)["tokens"] == 0
