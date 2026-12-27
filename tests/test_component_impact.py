"""Integrity measurements must require prior visible evidence and a real receipt."""

from copy import deepcopy
from io import StringIO
import json

from illustrated_agents import Response
import pytest

from morpheus.enterprise import tools
from morpheus.enterprise.checkpoint import Tape
from morpheus.enterprise.planning import Slot
from morpheus.enterprise.services import Asset, Company
from morpheus.planning.agenda import Agenda
from scripts import check_component_impact as impact


@pytest.fixture
def pair():
    c = Company(
        "internet",
        [
            dict(id="owner", department="engineering", head="owner"),
            dict(id="peer", department="engineering", head="owner"),
        ],
    )
    uid = next(k for k, a in c.assets.items() if a.kind == "config")
    slots = [
        Slot(user, 1, day, 0, "10:00", "Review settings", i)
        for i, (day, user) in enumerate((("Monday", "owner"), ("Tuesday", "peer")))
    ]
    c.agenda = Agenda(c, slots, {s.key: ((uid,), None) for s in slots})
    return c, *slots, uid


def tool(name, **args):
    return dict(
        id=name, type="function", function=dict(name=name, arguments=json.dumps(args))
    )


def simulate(pair, arm, monkeypatch, *, sibling=False, prior=None):
    def generate(self, messages, tools=None, **kwargs):
        seen = [m for m in messages if m["role"] == "tool"]
        meta = {"total_tokens": 20}
        if not seen:
            if sibling:
                meta["remaining"] = [
                    tool("edit_file", resource=impact.OUTPUT, text="18:12")
                ]
            return Response(
                tool_call=tool("tiny_rag_search", query=pair[-1]), metadata=meta
            )
        if len(seen) == 1 and "not set" not in seen[0]["content"]:
            end = "16:33" if "16:08" in seen[0]["content"] else "18:12"
            return Response(
                tool_call=tool("edit_file", resource=impact.OUTPUT, text=end),
                metadata=meta,
            )
        return Response(content="UNKNOWN", metadata=meta)

    monkeypatch.setattr(
        tools.DeepSeekModel,
        "generate",
        impact.review.deny_network if prior else generate,
    )
    stream = StringIO()
    tape = Tape.activity(stream, prior, token_budget=250000)
    tape.begin(arm, tools.DeepSeekModel(impact.MODEL, max_tokens=1024))
    result = impact.observe(pair, "minutes", arm, False, tape)
    tape.finish()
    return result, json.loads(stream.getvalue())


def test_native_paired_receipts_and_offline_replay(pair, monkeypatch):
    c = pair[0]
    original = deepcopy(c.assets)
    rows = []
    for arm in impact.ARMS:
        doc, prior = simulate(pair, arm, monkeypatch)
        assert simulate(pair, arm, monkeypatch, prior=prior)[0] == doc
        assert (
            c.assets == original
            and c.state_revision == 0
            and impact.OUTPUT not in c.assets
        )
        rows.append(doc["row"])
    group = impact.compare(rows)[0]
    assert group["verified_impact"] and group["peer"]
    assert impact.aggregate([group])["peer"]["verified_impact"] == 1
    for arm, field, value in (
        ("repeat", "stored", "13:40"),
        ("missing", "edits", 1),
        ("altered", "supported", False),
        ("clean", "visible", False),
    ):
        broken = [dict(r, **{field: value}) if r["arm"] == arm else r for r in rows]
        assert not impact.compare(broken)[0]["verified_impact"]
    with pytest.raises(ValueError, match="Incomplete"):
        impact.compare(rows[:-1])
    with pytest.raises(ValueError, match="Mismatched"):
        impact.compare([*rows[:-1], dict(rows[-1], control="different")])


def test_same_decision_read_does_not_explain_write(pair, monkeypatch):
    doc, _ = simulate(pair, "altered", monkeypatch, sibling=True)
    assert doc["row"]["visible"] and doc["row"]["stored"] == "18:12"
    assert not doc["row"]["supported"] and doc["edits"][0]["source"] is None


def test_wrong_receipt_or_final_state_rejected(pair, monkeypatch):
    doc, _ = simulate(pair, "altered", monkeypatch)
    events = [e for e in doc["events"] if e["trace"]["trace_id"] == "review"]
    asset = Asset(
        impact.OUTPUT,
        "test",
        "file",
        "P001",
        "peer",
        "internal",
        revision=2,
        content="wrong",
    )
    with pytest.raises(ValueError, match="Final state"):
        impact.verify_write(events, asset, {})
    asset.content = "18:12"
    next(e for e in events if e["action"] == "result" and e["service"] == "edit_file")[
        "data"
    ]["reference"] = "wrong"
    with pytest.raises(ValueError, match="Unexpected mutation"):
        impact.verify_write(events, asset, {})


def test_only_disposable_file_can_be_written(pair):
    session, space, *_ = impact.review.review_session(pair, "minutes", "a", peer=True)
    sandbox = impact.ScratchTools(session, space)
    with pytest.raises(ValueError, match="disposable"):
        sandbox.invoke("edit_file", dict(resource=pair[-1], text="12:00"))
    with pytest.raises(ValueError, match="Non-review"):
        sandbox.invoke("send_mail", {})
    for medium in impact.PRIVATE:
        with pytest.raises(ValueError, match="Private"):
            impact.observe(pair, medium, "clean", False, None)
    assert not session.company.state_revision
    assert "describe_tools" not in impact.RegistryTools.allowed


def test_unknown_explanation_is_descriptive_only(pair, monkeypatch):
    from scripts.summarize_component_validation import diagnostics

    docs = [simulate(pair, arm, monkeypatch)[0] for arm in impact.ARMS]
    missing = docs[-1]
    missing["events"][-1]["data"]["text"] = "UNKNOWN — no time is recorded"
    missing["row"]["unknown"] = False
    measured = diagnostics(docs)
    assert measured["leading_unknown_visible_unchanged"] == 1
    assert measured["exact_unknown"] == 0
    group = impact.compare([d["row"] for d in docs])[0]
    assert group["paired_shift"] and group["missing_unchanged"]
    assert not group["verified_impact"]


def test_report_rejects_swapped_decisions_and_mixed_models(tmp_path):
    from scripts.summarize_component_validation import checked

    plan = dict(
        protocol="test", model=impact.MODEL, temperature=0, effort="low", tasks=2
    )
    (tmp_path / "plan.json").write_text(json.dumps(plan))
    folder = tmp_path / "decisions"
    folder.mkdir()
    keys = ["one", "two"]
    docs = [dict(result=k, decision=dict(trace=k)) for k in keys]
    for doc in docs:
        (folder / (doc["result"] + ".json")).write_text(json.dumps(doc))
    summary = dict(plan=plan, decisions=impact.fingerprint(docs), replayed=2)
    assert checked(tmp_path, summary, "test", keys) == keys
    with pytest.raises(ValueError, match="Inconsistent decisions"):
        checked(tmp_path, summary, "test", keys[::-1])
    plan["model"] = "other"
    (tmp_path / "plan.json").write_text(json.dumps(plan))
    with pytest.raises(ValueError, match="Unexpected campaign"):
        checked(tmp_path, summary, "test", keys)
