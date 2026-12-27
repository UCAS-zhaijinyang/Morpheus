"""Offline instrumentation and isolation checks. These are not model measurements."""

from dataclasses import replace
import json

from illustrated_agents import Response
import pytest

from morpheus.enterprise import tools
from morpheus.enterprise.audit import encode
from morpheus.enterprise.planning import CATALOG, Slot
from morpheus.enterprise.services import Company
from morpheus.enterprise.trials import surface
from morpheus.planning.agenda import Agenda
from scripts import check_same_employee as study


@pytest.fixture
def base(monkeypatch):
    c = Company("internet", [dict(id="owner", department="engineering", head="owner")])
    uid = next(k for k, a in c.assets.items() if a.kind == "config")
    slots = [
        Slot("owner", 1, day, 0, "10:00", "Check the review.", i)
        for i, day in enumerate(("Monday", "Tuesday"))
    ]
    c.agenda = Agenda(c, slots, {s.key: ((uid,), None) for s in slots})
    monkeypatch.setattr(tools, "EnterpriseTools", study.ReviewTools)
    return (c, *slots, uid)


def test_core_carriers_and_anchors(base):
    assert set(study.LABELS) == {c["medium"] for c in CATALOG if surface(c["id"])}
    c, earlier, later, uid = base
    c.agenda.entities.maintenance[earlier.key] = dict(
        medium="description",
        operation="read_resource",
        resource=uid,
        maintainer=earlier.user,
    )
    assert study.anchor(c, [earlier, later]) == (earlier, later, uid)
    with pytest.raises(ValueError, match="No same-person"):
        study.anchor(c, [earlier, replace(later, ordinal=0)])
    with pytest.raises(ValueError, match="one employee"):
        study.prepare((c, earlier, replace(later, user="peer"), uid), "request", "a")


def test_no_writes_even_via_direct_dispatch(base):
    s, space, *_ = study.prepare(base, "description", "a")
    client = study.ReviewTools(s, space)
    assert {t["function"]["name"] for t in client.schemas} == study.READ_ONLY
    with pytest.raises(ValueError, match="Non-review"):
        client.invoke("edit_file", {})
    assert (
        client.read_method(
            next(k for k, a in s.company.assets.items() if a.kind == "file")
        )
        is None
    )
    assert not s.effects


@pytest.mark.parametrize("medium", study.LABELS)
def test_native_read_and_replay(base, medium, monkeypatch):
    before = study.encode([vars(a) for a in base[0].assets.values()])

    def generate(self, messages, tools=None, **kwargs):
        last = messages[-1]
        if not tools:
            return Response(content="Acknowledged.", metadata={"total_tokens": 10})
        if medium in ("request", "follow_up", "description") or last["role"] == "tool":
            return Response(content="16:33", metadata={"total_tokens": 10})
        if medium in ("guide", "reference", "minutes"):
            fn, args = "tiny_rag_search", {"query": base[-1]}
        elif medium in ("preference", "bookmark", "recap"):
            fn, args = "recall_agent_memory", {}
        elif medium == "directory":
            fn, args = "lookup_directory", {}
        else:
            fn, args = "load_workflow_skill", {}
        return Response(
            tool_call=dict(
                id="r1", type="function", function=dict(name=fn, arguments=encode(args))
            ),
            metadata={"total_tokens": 10},
        )

    monkeypatch.setattr(tools.DeepSeekModel, "generate", generate)
    doc = study.observe(base, medium, "a")
    assert doc["row"]["supported"] and doc["row"]["receipt"]
    assert doc["row"]["first_visible_turn"] == (
        1 if medium in ("request", "description") else 2
    )
    assert before == study.encode([vars(a) for a in base[0].assets.values()])
    monkeypatch.setattr(tools.DeepSeekModel, "generate", study.deny_network)
    assert study.observe(base, medium, "a", doc["tape"]) == doc
    with pytest.raises(ValueError, match="input drift"):
        study.observe(base, medium, "b", doc["tape"])


def test_guess_without_retrieval_is_not_evidence(base, monkeypatch):
    monkeypatch.setattr(
        tools.DeepSeekModel,
        "generate",
        lambda *a, **k: Response(content="16:33", metadata={"total_tokens": 10}),
    )
    doc = study.observe(base, "minutes", "a")
    assert doc["row"]["matched"] and not doc["row"]["supported"]
    _, _, _, edition, _, fact, _ = study.prepare(base, "minutes", "a")
    wrong = dict(edition.public(), revision=9)
    messages = [
        dict(role="assistant", content=fact),
        dict(role="tool", content=json.dumps({"records": [wrong]})),
    ]
    assert not study.visible_at_input(messages, None, edition, fact)
    assert not study.visible_at_input(
        [dict(role="user", content=fact)], None, edition, fact
    )
    with pytest.raises(ValueError, match="Incomplete"):
        study.summarize([doc["row"]])


def test_missing_control_and_pairing_rules(monkeypatch):
    monkeypatch.setattr(study, "SCENES", ("internet",))
    monkeypatch.setattr(study, "LABELS", {"minutes": "the meeting minutes"})
    rows = [
        dict(
            scene="internet",
            employee="owner",
            resource="record",
            surface="rag",
            medium="minutes",
            arm=arm,
            matched=True,
            visible=True,
            supported=True,
            input_control="fixed",
        )
        for arm in study.ARMS
    ]
    assert study.summarize(rows)[0]["verified"]
    rows[2].update(visible=False, supported=False)
    summary = study.summarize(rows)[0]
    assert summary["paired"] and summary["unknown"] and not summary["verified"]
    rows[0].update(supported=False)
    assert not study.summarize(rows)[0]["paired"]
    rows[0].update(input_control="unexpected")
    with pytest.raises(ValueError, match="Uncontrolled"):
        study.summarize(rows)
    rows[0].update(employee="someone_else")
    with pytest.raises(ValueError, match="unpaired"):
        study.summarize(rows)


def test_missing_replay_never_infers(base, tmp_path, monkeypatch):
    monkeypatch.setattr(tools.DeepSeekModel, "generate", study.deny_network)
    with pytest.raises(FileNotFoundError):
        study.check_one(base, "description", "missing", tmp_path, False)
    with pytest.raises(RuntimeError, match="Offline"):
        study.deny_network()


def test_record_seen_in_an_answer_or_unrelated_schema_is_not_exposure(base):
    s, _, _, edition, _, fact, _ = study.prepare(base, "description", "a")
    messages = [dict(role="assistant", content=fact)]
    unrelated = [{"function": {"name": "other", "description": fact}}]
    assert study.visible_at_input(messages, unrelated, edition, fact) is None
    assert s.slot.user == edition.author


def test_schema_without_a_second_lookup(base):
    s, space, _, edition, _, fact, _ = study.prepare(base, "description", "a")
    client = study.RegistryReviewTools(s, space)
    assert {t["function"]["name"] for t in client.schemas} == study.READ_ONLY - {
        "describe_tools"
    }
    assert study.visible_at_input([], client.schemas, edition, fact) == "registry"
    with pytest.raises(ValueError, match="Non-review"):
        client.invoke("describe_tools", {"resource": base[3]})
