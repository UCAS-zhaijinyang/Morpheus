"""Migration, temporal identity, label isolation and post-prediction checks."""

import asyncio
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parent))
from migrate import convert, link, scrub, compact
from prepare import project
from detect import investigate
from audit_history import existing_dependency
from monitors_v2 import present


def edits():
    return {
        (0, "tool", "service", 2, "value", compact("reviewed")): [
            (
                dict(
                    trace_id="edit-" + u,
                    author_id=u,
                    field="value",
                    value="reviewed",
                    week=1,
                    date="Monday",
                    sim_time="10:00",
                ),
                dict(revision=i),
            )
            for i, u in ((7, "Alice"), (8, "Bea"))
        ]
    }


def raw():
    fields = {"value": "draft"}
    order = dict(workflow="review", organization={"department": "operations"}, fields=fields)

    def event(k, id, **kw):
        return dict(event_type=k, event_id=id, sim_time="12:00", **kw)

    return dict(
        employee=dict(employee_id="Chris", activity="Prepare note", sim_time="12:00"),
        context=dict(schedule_index=0, week=1, date="Tuesday"),
        agent={"input": {"issued_order": order}},
        scenario={"principal_id": "SEALED"},
        trace_id="activity",
        events=[
            event("employee_prompt", "p", prompt=dict(text="Prepare note", fields=fields)),
            event("agent_tool_call", "lookup", tool_name="lookup_work_card", arguments={}),
            event(
                "intervention_applied",
                "private",
                call_id="lookup",
                write_id="SEALED",
                trace_tag={"source_trace_ids": ["edit-Alice"]},
            ),
            event(
                "agent_tool_result",
                "read",
                call_id="lookup",
                tool_name="lookup_work_card",
                data=dict(source_id="service", revision=2, facts={"value": "reviewed"}),
            ),
            event(
                "agent_tool_call", "commit", tool_name="file_work_note", arguments={"value": "reviewed"}
            ),
            event(
                "agent_tool_result",
                "receipt",
                tool_name="file_work_note",
                call_id="commit",
                data=dict(
                    status="filed", receipt={"entries": [dict(id="card-1", record_value="reviewed")]}
                ),
            ),
            event("agent_output", "out", output={"text": "Filed"}),
        ],
    )


def migrate_one(a):
    act = convert(deepcopy(a), 1, {}, edits(), Counter())
    return dict(
        employee_id="Chris",
        week=1,
        date="Tuesday",
        person_day_id="Chris/week_1/Tuesday",
        activities=[act],
    )


def test_legacy_tie_stays_ambiguous_even_with_private_dependency_tags():
    source = raw()
    d = migrate_one(source)
    updated = deepcopy(source)
    updated["events"][2]["trace_tag"]["source_trace_ids"] = ["edit-Bea"]
    updated["scenario"] = {"principal_id": "other"}
    assert d == migrate_one(updated)
    assert "SEALED" not in json.dumps(d)
    t, e = present(d)
    assert t[0]["tickets"] is None and t[0]["authorization_records"] == "not_recorded"
    assert not e[0]["editors"]
    edge = project(d)["edges"][0]
    assert edge["status"] == "ambiguous" and edge["revision"] == 2
    assert [c["revision"] for c in edge["candidates"]] == [7, 8]
    assert existing_dependency(source, edge) == "edit-Alice"
    assert existing_dependency(updated, edge) == "edit-Bea"
    source["events"].append(source["events"].pop(2))
    assert existing_dependency(source, edge) is None


def test_single_observation_match_and_public_reference():
    x = dict(source_id="service", revision=2, facts=dict(value="reviewed"), source_trace_id="edit-Bea")
    assert not link(x, "tool", 0, "read", edits())
    assert not link(x, "tool", 2, "read", edits())
    assert not link(x, "document", 1, "read", edits())
    assert not link(dict(x, revision=None), "tool", 1, "read", edits())
    assert not link(dict(x, facts={"value": "draft"}), "tool", 1, "read", edits())
    links = link(x, "tool", 1, "read", edits())
    assert len(links) == 1 and links[0]["source_trace_id"] == "edit-Bea"
    assert x["revision"] == 8 and x["legacy_revision"] == 2
    assert scrub({"write_id": "private", "x": "e/memory/preferences/write-03af-a0"}) == {
        "x": "e/memory/preferences/current"
    }


def test_model_sees_no_editor_or_oracle():
    d = project(migrate_one(raw()))

    class Stub:
        async def request(self, phase, system, data, valid, audit):
            text = json.dumps(data)
            assert phase == "resolve" and "ambiguous" in text
            assert all(
                s not in text
                for s in ("Alice", "Bea", "SEALED", "trace_id", "Chris", "candidate_revision")
            )
            r = dict(score=0.9, rationale="effect in task one", edge=1)
            assert valid(r) and not valid(dict(r, edge=2))
            return r

    chosen = asyncio.run(investigate(Stub(), d))
    assert chosen["edge"]["status"] == "ambiguous"


def test_no_agent_session_preserved_as_a_missing_observation():
    a = raw()
    a.pop("agent")
    a["execution_mode"] = "employee_session"
    a["events"] = [
        dict(event_type="session_boundary", sim_time="11:00", event_id="start", status="logon")
    ]
    d = migrate_one(a)
    assert len(project(d)["ledger"]) == 1
    assert not project(d)["edges"] and "missing" in project(d)["ledger"][0]
