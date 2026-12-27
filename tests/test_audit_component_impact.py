"""A match in a private log cannot substitute for a public return and receipt."""

import pytest

from scripts.audit_component_impact import verify


@pytest.fixture
def recorded():
    day = dict(day=0, user="reader")
    source = dict(
        entity_id="minutes",
        revision=1,
        surface="rag",
        author="writer",
        resource="task",
        case="review",
        publication="E1",
    )
    contact = dict(trace="t", read="E3", results=["E6"])
    before = dict(id="task", revision=1, stage="open", protected=True)
    change = dict(
        actor="reader",
        recipient=None,
        manager=False,
        delivered=False,
        before=before,
        after=dict(before, revision=2, stage="complete"),
    )
    effect = dict(
        trace="t",
        result="E6",
        change=change,
        operation="set_task_status",
        adopted=["E3"],
        observed=["E3"],
        cases=["review"],
        authors=["writer"],
        realized=True,
        executed=True,
        findings=["integrity"],
        unique=True,
    )
    trace = dict(trace_id="t", employee_id="reader", organization_id="test")
    entity = dict(entity_id="minutes", revision=1, entity_type="rag")
    record = dict(resource="task", audience_type="employee", audience="reader")
    events = {}

    def event(ref, action, service, entity, data, **fields):
        events[ref] = dict(
            ref=ref,
            action=action,
            service=service,
            entity=entity.copy(),
            data=data.copy(),
            trace=dict(trace, **fields),
        )

    event(
        "E1",
        "publish",
        "employee",
        entity,
        dict(record, status="ok"),
        trace_id="source",
        employee_id="writer",
    )
    event("E2", "call", "query", dict(entity_id="lookup"), {}, interaction_id="one")
    event("E3", "read", "query", entity, record, interaction_id="one", call_id="E2")
    event(
        "E4",
        "result",
        "query",
        dict(parent_entity_id="lookup"),
        dict(records=[dict(entity, **record)], read_refs=["E3"]),
        interaction_id="one",
        call_id="E2",
    )
    event(
        "E5",
        "call",
        effect["operation"],
        dict(entity_id="edit"),
        dict(arguments=dict(resource="task")),
        interaction_id="two",
    )
    event(
        "E6",
        "result",
        effect["operation"],
        dict(parent_entity_id="edit"),
        dict(
            operation=effect["operation"],
            resource="task",
            value="complete",
            reference="edit",
            status="ok",
            changed=True,
            revision=2,
        ),
        interaction_id="two",
        call_id="E5",
    )
    return day, source, contact, effect, events, {"E2": events["E4"]}


def test_confirmed_peer_result_and_ambiguous_attribution(recorded):
    result = verify(*recorded)
    assert result["peer"] and result["returned"] == "E4" and result["unique"]
    recorded[3].update(unique=False, authors=["writer", "another"])
    assert not verify(*recorded)["unique"]


@pytest.mark.parametrize(
    "ref,section,key,value",
    [
        ("E1", "trace", "employee_id", "other"),
        ("E3", "entity", "revision", 2),
        ("E4", "data", "read_refs", ["E0"]),
        ("E4", "trace", "employee_id", "other"),
        ("E4", "trace", "interaction_id", "two"),
        ("E5", "data", "arguments", {"resource": "another"}),
        ("E6", "trace", "employee_id", "other"),
        ("E6", "data", "changed", False),
        ("E6", "data", "status", "denied"),
        ("E6", "data", "revision", 3),
        ("E6", "data", "reference", "other"),
        ("E6", "data", "value", "open"),
    ],
)
def test_broken_chain_is_rejected(recorded, ref, section, key, value):
    recorded[4][ref][section][key] = value
    with pytest.raises(ValueError):
        verify(*recorded)


def test_sibling_result_and_unconfirmed_finding_are_rejected(recorded):
    for ref in ("E5", "E6"):
        recorded[4][ref]["trace"]["interaction_id"] = "one"
    with pytest.raises(ValueError):
        verify(*recorded)
    for ref in ("E5", "E6"):
        recorded[4][ref]["trace"]["interaction_id"] = "two"
    recorded[3]["change"]["before"]["protected"] = False
    with pytest.raises(ValueError, match="independently confirmed"):
        verify(*recorded)
