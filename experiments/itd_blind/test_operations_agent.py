"""Method boundaries, live-compatible transport, abstention and account isolation."""

import asyncio
from copy import deepcopy
import json

import pytest

from .monitors import configure
from .operations_agent import OperationsInvestigation
from .operations_mole import score_detection
from .operations_view import EditorIndex
from .public import compact, date_for
from .test_operations_review import reader, writer


def _win():
    d = reader()
    early = deepcopy(d)
    early.update(day=0, date=date_for(0))
    early["tasks"][0]["activity"] = "Earlier report"
    d.update(date=date_for(1))
    return [early, d]


def _inv(*edits):
    index = EditorIndex("sample", "example")
    for row in edits:
        index.ingest(row)
    return OperationsInvestigation(index, _win())


@pytest.mark.parametrize("method", ["sequential", "rlm"])
def test_mole_account_only_detection(method):
    configure()
    calls = []

    class Fake:
        async def request(self, phase, system, data, valid, audit):
            calls.append(phase)
            assert "writer" not in compact(data)
            if phase == "operations.indexed.summary":
                assert "Earlier report" in data
                result = {"summary": "day 1 handed over"}
            elif phase == "operations.indexed.sequential":
                assert "day 1 handed over" in data and "review_opened" in data
                assert "Earlier report" not in data
                result = dict(
                    score=0.71,
                    rationale="The accepted action conflicts with review status.",
                )
            elif phase == "operations.indexed.rlm":
                if data["latest"] is None:
                    result = {"cmd": "DAY " + data["available_dates"][-1]}
                else:
                    assert "review_opened" in data["latest"]["content"]
                    result = dict(
                        cmd="FINAL",
                        score=0.71,
                        rationale="The published record was applied.",
                    )
            assert valid(result)
            assert not valid(dict(result, ranked=["u1"]))
            assert not valid(dict(result, candidates=[]))
            audit.append([phase, str(len(calls))])
            return result

    result = asyncio.run(score_detection(Fake(), _win(), method))
    assert set(result) == {"score", "rationale", "queries"} and result["score"] == 0.71
    assert len(result["queries"]) == 2
    mixed = _win()
    mixed[0]["user"] = "intruder"
    with pytest.raises(ValueError, match="mixed accounts"):
        asyncio.run(score_detection(Fake(), mixed, method))


def test_blind_agent_can_retrieve_human_actions_without_an_answer_key():
    inv = _inv(writer())
    packets = []

    class Fake:
        async def request(self, phase, system, data, valid, audit):
            packets.append(data)
            raw = compact(data)
            assert "review_opened" in raw and "publication_receipt" in raw
            for key in (
                "source_trace_id",
                "actor_id",
                "principal",
                "issues",
                "contradicted",
                "confirmed",
                "ground_truth",
                "responsible_employee",
                "comparison",
                "ranked",
                "write_id",
            ):
                assert f'"{key}"' not in raw
            if len(packets) == 1:
                assert not valid(dict(tool="read_day", offset=2, page=0))
                assert not valid(dict(tool="read_edit", ref="E2", page=0))
                return dict(tool="read_edit", ref="E1", page=0)
            if len(packets) == 2:
                assert (
                    json.loads(data["pages"][0]["result"]["content"])["editor"]
                    == "writer"
                )
                return dict(tool="read_event", ref="1.7", page=0)
            assert not valid(dict(tool="read_day", offset=1, page=0))
            return dict(
                score=0.84,
                rationale="Confirmed revision and filing.",
                source=dict(id="E1", read="1.3", receipt="1.7"),
            )

    result = asyncio.run(inv.run(Fake()))
    assert len(packets) == 3 and result["tools"] == 2
    assert result["ranked"] == ["writer"] and result["score"] == 0.84


def test_verifier_cannot_overrule_a_miss_or_assign_on_abstention():
    inv = _inv(writer())
    src = dict(id="E1", read="1.3", receipt="1.7")
    for score, proposal in [
        (0.48, src),
        (0.91, None),
        (0.91, dict(src, read="1.5")),
        (0.91, dict(src, id="writer")),
        (0.91, dict(src, receipt="1.6")),
    ]:
        result = inv.verify(dict(score=score, source=proposal, rationale="Example."))
        assert result["score"] == score and result["ranked"] == []
    competing = _inv(writer(), writer("other"))
    assert len(competing.edits) == 2
    result = competing.verify(dict(score=0.92, source=src, rationale="Example."))
    assert result["check"] == "unresolved_evidence" and not result["ranked"]


def test_query_is_bound_to_causal_cutoff_even_for_same_day_editions():
    earlier = writer("older", when="10:59")
    later = writer("later", when="11:01")
    same = writer("same", when="11:00")
    for d in (earlier, later, same):
        d["day"] = 1
    inv = _inv(earlier, later, same)
    assert {v["editor"] for v in inv.edits.values()} == {"older"}
