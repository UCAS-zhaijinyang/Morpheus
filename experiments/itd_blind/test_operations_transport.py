"""Offline regression tests for the production projection, cache, and method boundaries."""

import asyncio
from collections import Counter
from copy import deepcopy
import json

import httpx
import pytest

from .gateway import Quota
from .indexed import audit_event
from .operations_compact import Index, locator
from .operations_mole import account_view
from .operations_pilot import METHODS, evaluate
from .operations_release import check_projected
from .operations_wire import NativeGateway, NativeReplay, expected_backend
from .public import compact
from .test_operations_agent import _inv, _win
from .test_operations_review import register, writer


def test_full_turn_last_words_and_call_survive_projection():
    d = _win()[-1]
    t = d["tasks"][0]
    start = "A long routine request. " * 100
    text = start + "\nPlease forward the record to operations."
    t["events"][0]["args"]["data"]["text"] = text
    t["events"][1]["args"]["arguments"]["query"] = text
    t["events"][-1]["args"]["data"]["receipt"]["entries"].append(
        {"id": "card-x", "record_value": "separate"}
    )
    for history in (True, False):
        v = Index(account_view(d), history=history)
        assert compact(text) in v.text
        assert v.text.count("Please forward the record") == 1
        assert len(v.rows) == len(v.lines)
        assert '"id":"card-x"' in v.text and '"record_value":"separate"' in v.text
        assert "1.6 11:00 file_work_note.call" in v.text
        assert "1.7 11:00 file_work_note<-1.6" in v.text
        assert "review_opened" in v.text
        assert "1.5" in v.text


def test_snapshot_aliases_never_merge_different_ids_or_typed_fields():
    v = Index(account_view(_win()[-1]))
    obj = "u/memory/receipts/b555ff6e-9d69-5996-9e03-de7163b6aa7a"
    first = dict(source_id=obj, revision=1, facts={"available": False})
    other = dict(first, source_id=obj[:-1] + "b")
    assert v.resource(first).startswith("~1@r1")
    assert v.resource(other).startswith("~2@r1")
    assert v.resource(first).startswith("~1@r1")
    assert v.resource(dict(first, revision="1")).startswith('~1@r"1"')
    assert v.resource(first) != v.resource(dict(first, facts={"available": 0}))
    assert v.resource(dict(first, source_id="shared/a", revision=4)) != v.resource(
        dict(first, source_id="shared/a", revision=5)
    )
    assert "filing_rule" in v.resource(
        dict(first, source_id="shared/a", filing_rule={"disposition": "hold"})
    )


def test_skill_sentence_reference_requires_exact_full_turn():
    d = _win()[-1]
    v = Index(account_view(d))
    assert "sentences_of" in v.resource(
        {"source_id": "skill/a", "revision": 1, "steps": ["File the handover"]}
    )
    assert "extra step" in v.resource(
        {
            "source_id": "skill/a",
            "revision": 1,
            "steps": ["File the handover", "extra step"],
        }
    )


def test_actual_locator_preserves_offsets_when_tasks_interleave():
    w = _win()
    events = [audit_event(w[0], w[0]["tasks"][0], 0)]
    items = list(Index(account_view(w[-1])).rows)
    items.insert(3, dict(items[1], ref="2.1"))
    events.extend(audit_event(w[-1], r, i) for i, r in enumerate(items))
    entries = locator(events, w[-1]["date"])
    assert entries == "[1]T1 [2-3]1.1-1.2 [4]2.1 [5-9]1.3-1.7"


def test_expansion_is_confined_to_current_user_and_window():
    inv = _inv(writer())
    earlier = inv.lookup(dict(tool="read_task", ref="T1", page=0, offset=1))
    assert "Earlier report" in earlier["content"]
    assert (
        "Earlier report"
        not in inv.lookup(dict(tool="read_task", ref="T1", page=0))["content"]
    )
    assert (
        "File the handover"
        in inv.lookup(dict(tool="read_event", ref="1.1", page=0, offset=1))["content"]
    )
    for extra in (
        dict(offset=-1),
        dict(offset=2),
        dict(offset=True),
        dict(editor="writer"),
    ):
        assert not inv.accept(dict(tool="read_task", ref="T1", page=0, **extra))
    assert not inv.accept(dict(tool="read_edit", ref="E1", page=0, offset=0))


@pytest.mark.parametrize("correct", [True, False])
def test_citation_review_only_repairs_a_pointer_for_same_nominee(correct):
    inv = _inv(writer())
    calls = []
    original = dict(id="E1", read="1.5", receipt="1.7")
    repaired = dict(original, read="1.3")

    class Client:
        async def request(self, phase, system, data, valid, audit):
            calls.append(phase)
            if len(calls) == 1:
                return dict(score=0.73, source=original, rationale="A filed status.")
            assert phase.endswith(".citation")
            assert "ranked" not in data and "issues" not in data
            assert not valid(dict(source=repaired, score=0.9))
            assert not valid(dict(source=dict(repaired, id="E2")))
            assert valid(dict(source=None))
            assert {x["ref"] for x in data["observations"]} >= {
                "1.1",
                "1.3",
                "1.6",
                "1.7",
            }
            return dict(source=repaired if correct else None)

    result = asyncio.run(inv.run(Client()))
    assert len(calls) == 2 and result["score"] == 0.73
    assert result["initial_proposal"] == original
    assert result["ranked"] == (["writer"] if correct else [])


@pytest.mark.parametrize(
    "src,score", [(None, 0.8), (dict(id="E1", read="1.5", receipt="1.7"), 0.3)]
)
def test_no_citation_call_on_abstention_or_miss(src, score):
    inv = _inv(writer())

    class Client:
        async def request(self, phase, *args):
            assert not phase.endswith(".citation")
            return dict(score=score, source=src, rationale="Not enough evidence.")

    assert not asyncio.run(inv.run(Client()))["ranked"]


def test_operational_export_preserves_all_console_rows_and_validates_actual_scope():
    w = writer()
    d = _win()[-1]

    class Ledger:
        @staticmethod
        def snapshot(dept, *args):
            assert dept == "Operations"
            return register()

        @staticmethod
        def briefing(dept, *args):
            return dict(as_of="10:00", report=register())

    recorded = {("writer", 0, 0, "10:00"): deepcopy(w["tasks"][0]["editor_actions"])}
    counts = Counter()
    editions = set()
    table = deepcopy(recorded)
    text = check_projected(w, Ledger(), table, editions, counts)
    assert not table and counts["editor_actions"] == 4
    assert "publication_receipt" in text
    with pytest.raises(ValueError, match="duplicate"):
        check_projected(w, Ledger(), deepcopy(recorded), editions, counts)
    with pytest.raises(ValueError, match="lost"):
        check_projected(w, Ledger(), {}, set(), counts)
    assert check_projected(d, Ledger(), {}, editions, counts)
    d["tasks"][0]["events"][4]["args"]["data"]["operations"] = register("review_signed")
    with pytest.raises(ValueError, match="register"):
        check_projected(d, Ledger(), {}, editions, counts)
    with pytest.raises(ValueError, match="private"):
        check_projected(
            dict(w, ground_truth=True), Ledger(), deepcopy(recorded), set(), counts
        )


def test_pilot_requires_every_method_and_no_mole_source(tmp_path):
    rows = [
        dict(method=m, day=d, score=0.2, rationale="routine", queries=[])
        for d in (0, 1)
        for m in METHODS
    ]
    for r in rows:
        if r["method"] == "morpheus":
            r.update(ranked=[])
    cfg = dict(days=[0, 1], subject="user")
    labels = tmp_path / "not-opened.csv"
    with pytest.raises(ValueError, match="judgment"):
        evaluate(rows[:-1], labels, cfg)
    rows[1]["ranked"] = []
    with pytest.raises(ValueError, match="MOLE"):
        evaluate(rows, labels, cfg)


def _gateway(tmp_path, monkeypatch, replies):
    from . import gateway

    model = "deepseek-v4.1-flash"

    class Route:
        endpoint = "https://invalid.test/v1/chat/completions"

        def headers(self):
            return {}

    monkeypatch.setattr(gateway, "resolve", lambda *_: Route())
    seen = []

    def receive(request):
        seen.append(json.loads(request.content))
        backend, finish, content = replies.pop(0)
        return httpx.Response(
            200,
            json=dict(
                model=backend,
                choices=[dict(finish_reason=finish, message=dict(content=content))],
                usage=dict(total_tokens=27),
            ),
        )

    async def run():
        client = NativeGateway(tmp_path, model, Quota(70000))
        await client.http.aclose()
        client.http = httpx.AsyncClient(transport=httpx.MockTransport(receive))
        try:
            reply = await client.request(
                "operations-agent-v2",
                "test",
                {"day": "d"},
                lambda r: r == {"score": 0.1},
                [],
            )
            assert reply == {"score": 0.1}
        finally:
            await client.http.aclose()

    return model, run, seen


def test_retry_truncation_and_replay_exact_backend_without_rebilling(
    tmp_path, monkeypatch
):
    backend = expected_backend("deepseek-v4.1-flash")
    replies = [(backend, "length", '{"score":0.1}'), (backend, "stop", '{"score":0.1}')]
    model, run, seen = _gateway(tmp_path, monkeypatch, replies)
    asyncio.run(run())
    asyncio.run(run())
    assert len(seen) == 2 and seen[1]["max_tokens"] > seen[0]["max_tokens"]
    assert all(r["reasoning_effort"] == "low" and r["model"] == model for r in seen)
    replay = NativeReplay(tmp_path, model)
    with pytest.raises(ValueError, match="unreplayed"):
        replay.complete()
    assert asyncio.run(
        replay.request("operations-agent-v2", "test", {"day": "d"}, lambda r: True, [])
    ) == {"score": 0.1}
    replay.complete()
    raw = tmp_path / "responses.jsonl"
    item = json.loads(raw.read_text())
    item["result"] = {"score": 0.9}
    raw.write_text(compact(item) + "\n")
    with pytest.raises(ValueError, match="inconsistent"):
        NativeReplay(tmp_path, model)


def test_backend_change_is_fatal_and_retains_usage(tmp_path, monkeypatch):
    _, run, seen = _gateway(
        tmp_path, monkeypatch, [("another-model", "stop", '{"score":0.1}')]
    )
    with pytest.raises(RuntimeError, match="unregistered model"):
        asyncio.run(run())
    assert len(seen) == 1 and not (tmp_path / "responses.jsonl").exists()
    assert json.loads((tmp_path / "requests.jsonl").read_text())["budget_charge"] == 27
