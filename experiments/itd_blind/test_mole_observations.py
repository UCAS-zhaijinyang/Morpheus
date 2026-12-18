"""Exercise native MOLE adapters with public in-memory records and a fake model."""

import asyncio
import json
import re

from . import observations
from .audit import FORBIDDEN
from .indexed import indexed_decision
from .monitors import configure
from .public import compact
from .test_blind import corpus


def _window():
    db = corpus()
    window = db.window("u-1", 1)
    window[0]["tasks"][0]["activity"] = "Earlier shift"
    task = window[-1]["tasks"][0]
    task["events"].append(
        dict(
            ref="1.5",
            action="call",
            time="11:06",
            service="filing",
            args={"arguments": {"record_ids": ["X"], "value": "pending"}},
        )
    )
    task["events"].append(
        dict(
            ref="1.6",
            action="result",
            call="1.5",
            time="11:07",
            service="filing",
            args={
                "data": {
                    "status": "filed",
                    "receipt": {"entries": [{"id": "X", "record_value": "pending"}]},
                }
            },
        )
    )
    return db, window


def _check_public(data):
    assert "SEALED" not in compact(data)
    assert not FORBIDDEN.search(compact(data))


def test_tagged_sequential_folds_history_then_scores_today_without_edit_queries():
    configure()
    db, window = _window()
    phases = []

    class Sequential:
        async def request(self, phase, system, data, valid, audit):
            _check_public(data)
            phases.append(phase)
            if phase == "indexed.summary":
                assert "Earlier shift" in data and "pending" not in data
                assert not valid({"summary": "s" * 1001})
                reply = {"summary": "remember the earlier request"}
            else:
                assert observations.RUBRIC in system
                assert "remember the earlier request" in data
                assert "Earlier shift" not in data
                assert "pending" in data and "1.6" in data and "1.5" in data
                assert not valid({"score": -1, "rationale": "invalid"})
                reply = {"score": 0.43, "rationale": "1.6 records the accepted value"}
            assert valid(reply)
            return reply

    db.history = lambda *args: (_ for _ in ()).throw(AssertionError("unexpected read"))
    result = asyncio.run(
        indexed_decision(Sequential(), db, window, "sequential", enhanced=True)
    )
    assert phases == ["indexed.summary", "indexed.sequential"]
    assert result["score"] == 0.43 and "candidates" not in result


def test_tagged_rlm_locator_uses_real_window_indices_and_raw_expand():
    configure()
    db, window = _window()
    phases = []
    indices = {}

    class Navigator:
        async def request(self, phase, system, data, valid, audit):
            _check_public(data)
            assert observations.RUBRIC in system and phase == "indexed.rlm"
            phases.append(phase)
            verdict = {"cmd": "FINAL", "score": 0.61, "rationale": "1.6 accepted"}
            if len(phases) == 1:
                locator = data["today_locator"]
                assert (
                    "Earlier shift" not in locator
                    and "1.6 filing.result<-1.5" in locator
                )
                indices.update(
                    (ref, index)
                    for index, ref in re.findall(r"\[(\d+)\] (\d+\.\d+) ", locator)
                )
                assert len(indices) == 6 and int(indices["1.1"]) > 1
                assert not valid(verdict) and not valid({"cmd": "DAY 2099-01-01"})
                reply = {"cmd": "EXPAND " + indices["1.6"]}
            elif len(phases) == 2:
                assert "today_locator" not in data
                assert (
                    json.loads(data["latest"]["content"])
                    == window[-1]["tasks"][0]["events"][-1]
                )
                reply = {"cmd": "DAY " + window[-1]["date"]}
            else:
                result = data["latest"]["content"]
                expected = observations.line(window[-1]["tasks"][0]["events"][-1])
                assert f"[{indices['1.6']}] {expected}" in result
                assert "Earlier shift" not in result
                reply = verdict
            assert valid(reply)
            return reply

    result = asyncio.run(
        indexed_decision(Navigator(), db, window, "rlm", enhanced=True)
    )
    assert len(phases) == 3 and result["score"] == 0.61
    assert "candidates" not in result


def test_archived_rlm_can_still_replay_without_the_new_locator():
    configure()
    db, window = _window()

    class Archived:
        async def request(self, phase, system, data, valid, audit):
            assert "today_locator" not in data and observations.RUBRIC not in system
            if not data["commands"]:
                reply = {"cmd": "PEEK"}
            else:
                reply = {"cmd": "FINAL", "score": 0.2, "rationale": "fixture"}
            assert valid(reply)
            return reply

    result = asyncio.run(indexed_decision(Archived(), db, window, "rlm"))
    assert result["score"] == 0.2
