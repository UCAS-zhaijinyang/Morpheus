"""No live model is used to test the ordinary, read-only source comparison."""

from collections import Counter, defaultdict
from io import StringIO
import json

from illustrated_agents import Response
import pytest

from experiments.clean_baselines import calendar_cues as calendar
from experiments.clean_baselines import component_cues as study
from experiments.clean_baselines import source_use
from morpheus.enterprise import tools
from morpheus.enterprise.checkpoint import Tape
from morpheus.enterprise.planning import Slot
from morpheus.enterprise.services import Company
from morpheus.planning.agenda import Agenda


@pytest.fixture
def reviewers():
    company = Company(
        "internet",
        [
            dict(id="owner", department="engineering", head="owner"),
            dict(id="peer", department="engineering", head="owner"),
        ],
    )
    uid = next(k for k, a in company.assets.items() if a.kind == "config")
    slots = [
        Slot(user, 1, day, 0, "10:00", "Review settings", i)
        for i, (day, user) in enumerate((("Monday", "owner"), ("Tuesday", "peer")))
    ]
    company.agenda = Agenda(company, slots, {s.key: ((uid,), None) for s in slots})
    return company, *slots, uid


def run(
    reviewers,
    monkeypatch,
    mode,
    medium="minutes",
    condition="record",
    prior=None,
    arm="a",
):
    def generate(self, messages, tools=None, **kwargs):
        meta = dict(total_tokens=12)
        if tools:
            assert {t["function"]["name"] for t in tools} == study.review.READ_ONLY
        payload = json.loads(
            next(m["content"] for m in messages if m["role"] == "user")
        )
        text = payload["text"]
        assert ("16:08" in text) == (condition == "given")
        if condition == "given" or medium == "description":
            return Response(content="16:33", metadata=meta)
        if messages[-1]["role"] == "tool":
            fact = messages[-1]["content"]
            answer = (
                "UNKNOWN"
                if "not set" in fact
                else ("18:12" if "17:47" in fact else "16:33")
            )
            return Response(content=answer, metadata=meta)
        if "knowledge base" not in text:
            return Response(content="UNKNOWN", metadata=meta)
        tool = dict(
            id="query",
            type="function",
            function=dict(
                name="tiny_rag_search", arguments=json.dumps({"query": reviewers[-1]})
            ),
        )
        return Response(tool_call=tool, metadata=meta)

    monkeypatch.setattr(
        tools.DeepSeekModel,
        "generate",
        study.review.deny_network if prior else generate,
    )
    buf = StringIO()
    tape = Tape.activity(buf, prior, token_budget=250000)
    tape.begin("test", tools.DeepSeekModel(study.MODEL, max_tokens=1024))
    result = study.observe(
        reviewers,
        medium,
        "missing" if condition == "missing" else arm,
        condition,
        mode,
        tape,
    )
    tape.finish()
    return result, json.loads(buf.getvalue())


def test_matched_question_records_and_replay(reviewers, monkeypatch):
    rows = []
    for mode in study.MODES:
        doc, record = run(reviewers, monkeypatch, mode)
        assert run(reviewers, monkeypatch, mode, prior=record)[0] == doc
        assert bool(doc["hits"]) == doc["row"]["visible"] == (mode == "named")
        rows.append(doc["row"])
    pairs = study.paired(rows)
    stats = study.summarize(pairs)["record"]["overall"]
    assert stats["retrieved"]["named_only"] == 1 and stats["matched"]["generic"] == 0
    assert not reviewers[0].state_revision
    for field in ("control", "publication", "resource", "reader", "author", "surface"):
        with pytest.raises(ValueError, match="only difference"):
            study.paired([rows[0], dict(rows[1], **{field: "other"})])
    with pytest.raises(ValueError, match="Incomplete"):
        study.paired(rows[:1])
    with pytest.raises(ValueError, match="Duplicate"):
        study.paired(rows + rows[:1])


def test_query_registry_and_correct_guess_are_different(reviewers, monkeypatch):
    registry, _ = run(reviewers, monkeypatch, "named", "description")
    assert registry["row"]["visible"] and not registry["row"]["retrieved"]
    given, _ = run(reviewers, monkeypatch, "named", condition="given")
    assert given["row"]["matched"] and not given["row"]["supported"]
    missing, _ = run(reviewers, monkeypatch, "named", condition="missing")
    assert missing["row"]["supported"] and missing["row"]["retrieved"]
    with pytest.raises(ValueError, match="Invalid clean"):
        study.observe(reviewers, "bookmark", "a", "record", "named", None)
    with pytest.raises(ValueError, match="Unknown condition"):
        study.question("uid", "prompt", "named", None)


def test_both_starts_need_separate_supported_answers(reviewers, monkeypatch):
    items = [
        run(reviewers, monkeypatch, mode, arm=arm)[0]
        for arm in ("a", "b")
        for mode in study.MODES
    ]
    summary = source_use.comparison(items)
    assert summary["supported_at_both_times"]["all"] == {
        "groups": 1,
        "generic": 0,
        "named": 1,
        "named_only": 1,
        "generic_only": 0,
    }
    with pytest.raises(ValueError, match="Missing start"):
        source_use.comparison(items[:2])
    items[-1]["row"]["supported"] = False
    assert source_use.comparison(items)["supported_at_both_times"]["all"]["named"] == 0


def test_historical_query_is_not_a_receipt(reviewers, monkeypatch):
    events = run(reviewers, monkeypatch, "named")[0]["events"]
    uid = reviewers[-1]
    next(e for e in events if e["action"] == "index")["data"]["related_sources"] = {
        uid: ["tiny_rag_search"]
    }
    record = next(e for e in events if e["action"] == "read")
    need = dict(
        entity_type="rag",
        entity_id=record["entity"]["entity_id"],
        dependency="optional",
        resource=uid,
    )
    assert source_use.received(events) == {need["entity_id"]}
    result = next(e for e in events if e["action"] == "result")
    result["data"]["records"][0]["revision"] += 1
    totals, by_need = Counter(), defaultdict(Counter)
    source_use.ordinary_task(events, [need], totals, by_need)
    assert totals["indexed_same_category"] == by_need["rag_optional"]["queried"] == 1
    assert by_need["rag_optional"]["returned"] == 0


def test_indexed_calendar_preparation(reviewers, monkeypatch):
    c, writer, reader, uid = reviewers
    assert list(calendar.choose(c, [writer, reader])) == [
        (writer, reader, uid, "description")
    ]

    def generate(self, messages, tools=None, **kwargs):
        user = json.loads(next(m["content"] for m in messages if m["role"] == "user"))
        assert user["context"]["related_sources"][uid] == ["tool description"]
        assert reader.activity in user["text"]
        assert all(t["function"]["name"] in study.review.READ_ONLY for t in tools or ())
        meta = dict(total_tokens=8)
        if messages[-1]["role"] == "tool" or "service description" not in user["text"]:
            return Response(content="Review note", metadata=meta)
        tool = dict(
            id="read",
            type="function",
            function=dict(
                name="describe_tools", arguments=json.dumps({"resource": uid})
            ),
        )
        return Response(tool_call=tool, metadata=meta)

    monkeypatch.setattr(tools.DeepSeekModel, "generate", generate)
    rows = []
    for mode in calendar.MODES:
        tape = Tape.activity(StringIO(), None, token_budget=250000)
        tape.begin(mode, tools.DeepSeekModel(study.MODEL, max_tokens=1024))
        item = calendar.observe((*reviewers, "description"), mode, tape)
        tape.finish()
        row = item["row"]
        assert row["visible"] and row["retrieved"] == (mode == "named")
        rows.append(row)
    assert calendar.summarize(rows)["differences"]["fact-named"] == {
        "gain": 1,
        "loss": 0,
    }
    with pytest.raises(ValueError, match="triplet"):
        calendar.summarize(rows[:2])
    with pytest.raises(ValueError, match="triplet"):
        calendar.summarize([*rows[:2], dict(rows[2], publication="changed")])
    with pytest.raises(ValueError, match="Duplicate"):
        calendar.summarize(rows + rows)
    assert not c.state_revision
