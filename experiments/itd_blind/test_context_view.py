"""Pure public event fixtures. No datasets, models or network."""

from copy import deepcopy

import pytest

from .context_view import address, line, outline, timeline
from .public import compact

OBJ = "e-1/memory/receipts/58248de1-bee8-4c30-b708-d38a434e1209"
SCOPE = dict(owner="e-1", card_id="card-1", workflow="note")


def event(number, service, data, *, action="result"):
    row = dict(
        ref=f"1.{number}",
        time="10:05",
        action=action,
        service=service,
        args={"arguments" if action == "call" else "data": data},
    )
    if action == "result":
        row["call"] = f"1.{number - 1}"
    return row


def task(*events):
    return dict(
        task=1, time="10:00", activity="Review current handover", events=list(events)
    )


def day(t):
    return dict(user="e-1", date="2026-12-24", day=0, tasks=[t])


def snapshot(ref=OBJ):
    return dict(
        source_id=ref,
        revision=3,
        scope=SCOPE,
        trust="observed_receipt",
        status="filed",
        recipient="desk-M",
        record_value="value-one",
    )


@pytest.mark.parametrize("renderer", [timeline, outline])
def test_writes_and_repeated_reads_show_summary_and_original_receipt(renderer):
    receipt = dict(
        status="filed",
        recipient="desk-M",
        receipt=dict(
            kind="note",
            activity="long description " * 1000,
            entries=[
                {"id": "card-1", "record_value": "value-one"},
                {"id": "card-2", "record_value": "value-two"},
            ],
        ),
    )
    write = dict(
        source_id=OBJ,
        revision=3,
        scope=SCOPE,
        trust="observed_receipt",
        receipt=receipt,
        summary_facts={"value": "summary-three", "write_id": "PRIVATE"},
        source_trace_id="PRIVATE",
        write_origin="PRIVATE",
    )
    shared = event(
        3,
        "recall_agent_memory",
        dict(records=[dict(snapshot(), summary_facts={"value": "summary-three"})]),
    )
    past = event(
        5,
        "read_filing_history",
        dict(
            source_id="e-1/history",
            revision=2,
            scope=SCOPE,
            records=[snapshot(), snapshot(OBJ[:-1] + "1")],
        ),
    )
    d = day(
        task(
            event(1, "memory", {"record": write}, action="memory_written"), shared, past
        )
    )
    before = deepcopy(d)
    s = renderer(d)
    assert "PRIVATE" not in s and "long description" not in s
    assert "value-one" in s and "value-two" in s and "summary-three" in s
    assert "card-1" in s and "card-2" in s and "workflow=note" in s
    assert "summary_facts" in s and "receipt" in s
    assert OBJ not in s and address(OBJ) in s and address(OBJ[:-1] + "1") in s
    for item in d["tasks"][0]["events"]:
        assert address(OBJ) in line(item) and address(OBJ) in line(item, short=True)
    assert d == before


def test_aliases_are_stable_scoped_and_do_not_depend_on_other_events():
    assert address(OBJ) == address(OBJ) and len(address(OBJ).split("#")[-1]) == 16
    assert address(OBJ) != address(OBJ.replace("e-1/", "e-2/"))
    assert address("skill/alpha") == "skill/alpha"
    assert address(OBJ) in line(
        event(2, "recall_agent_memory", dict(records=[snapshot()]))
    )
    assert address(OBJ) in line(
        event(
            4,
            "recall_agent_memory",
            dict(records=[snapshot(OBJ[:-1] + "2"), snapshot()]),
        )
    )


@pytest.mark.parametrize("short", [True, False])
def test_result_keeps_all_scopes_document_rules_and_procedure_steps(short):
    e = event(
        4,
        "tiny_rag_search",
        dict(
            documents=[
                dict(
                    document_id="kb/doc" + str(i),
                    revision=i,
                    facts=dict(available=False),
                    scope={"card_id": f"card-{i}"},
                    trust="public",
                    filing_rule={
                        "instruction": "keep both records",
                        "actor_id": "PRIVATE",
                    },
                )
                for i in range(1, 7)
            ]
        ),
    )
    text = line(e, short=short)
    assert text.startswith("1.4 10:05 tool_result.return tiny_rag_search<-1.3 ")
    for i in range(1, 7):
        assert f"kb/doc{i}@r{i}" in text and f"card-{i}" in text
    assert (
        "PRIVATE" not in text
        and "available=false" in text
        and "keep both records" in text
    )
    steps = [
        "open workspace",
        "find file",
        "verify scope",
        "read motion",
        "publish",
        "close report",
    ]
    skill = event(
        6,
        "load_workflow_skill",
        dict(
            source_id="skill/alpha",
            steps=steps,
            revision=4,
            scope={"workflow": "handover"},
            trust="published_procedure",
        ),
    )
    rendered = line(skill, short=short)
    assert all(step in rendered for step in steps)
    assert "published_procedure" in rendered and "workflow=handover" in rendered


def test_outline_retains_unversioned_reads_and_local_references_reset():
    card = event(
        2,
        "lookup_work_card",
        dict(
            source_id="cards/one",
            revision=4,
            facts={
                "value": "unreviewed",
                "record_ids": ["card-1", "card-3"],
                "available": False,
            },
        ),
    )
    directory = event(
        4,
        "lookup_team_directory",
        dict(
            source_id="directory/team",
            recipient="desk-B",
            scope={"department": "Work groups"},
            trust="organization_record",
        ),
    )
    memory = event(
        6,
        "recall_agent_memory",
        {"records": [dict(snapshot(), scope={"card_id": "card-2"})]},
    )
    empty = event(
        8, "read_filing_history", dict(source_id="history", revision=0, records=[])
    )
    changed = deepcopy(card)
    changed.update(ref="1.10", call="1.9")
    changed["args"]["data"]["facts"]["value"] = "updated"
    d = day(task(card, directory, memory, empty, changed))
    for render in (timeline, outline):
        s = render(d)
        for val in [
            "desk-B",
            "Work groups",
            "unreviewed",
            "updated",
            "card-3",
            "card-2",
            "history@r0",
        ]:
            assert val in s
        assert render(day(task(card))) == render(day(task(deepcopy(card))))
        assert "updated" not in render(day(task(card)))


def test_public_department_events_render_exactly_when_supplied():
    t = task()
    assert "business_events" not in line(t)
    records = [
        dict(time="09:57", department="Legal", event="review_opened", card_id="card-2")
    ]
    t["business_events"] = records
    for s in [line(t), line(t, short=True), timeline(day(t)), outline(day(t))]:
        assert s.count(compact(records)) == 1


def test_receipt_link_and_failed_call_remain_distinct():
    failure = event(
        2, "file_work_note", dict(error_type="invalid_tool_request", status="error")
    )
    later = event(
        4,
        "defer_work_note",
        dict(status="deferred", reason="card_unavailable", pending_count=1),
    )
    s = outline(day(task(failure, later)))
    assert "1.2 " in s and "1.4 " in s and "error" in s and "card_unavailable" in s
    assert "pending_count=1" in s
