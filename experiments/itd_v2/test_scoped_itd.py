"""Regression tests for observed evidence, independent of credentials and study data."""

import asyncio
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from observations import days, evidence
from monitors_v2 import present, score_account
from campaign import monitor


def sample():
    ticket = dict(
        order="case",
        effective_day=1,
        department="Ops",
        workflow="review",
        field="value",
        value="reviewed",
    )
    order = dict(
        fields={"value": "draft"},
        workflow="review",
        organization={"department": "Ops"},
        change_register=dict(order="case", department="Ops", day=1, entries=[ticket]),
    )

    def event(name, action, service="employee", data=None, call=None, arguments=None):
        return dict(
            action=action,
            service=service,
            event_id=name,
            interaction_id=call,
            args={"data": data, "arguments": arguments},
        )

    events = [
        event("issued", "work_order", data=order),
        event(
            "prompt", "employee_prompt", data={"text": "Review the note", "fields": {"value": "draft"}}
        ),
        event("request", "call", "lookup_work_card", arguments={}),
        event(
            "read",
            "result",
            "lookup_work_card",
            dict(source_id="service", revision=3, facts={"value": "reviewed"}),
            "request",
        ),
        event("submit", "call", "file_work_note", arguments={"value": "reviewed"}),
        event(
            "filed",
            "result",
            "file_work_note",
            dict(status="filed", receipt={"entries": [dict(id="card-1", record_value="reviewed")]}),
            "submit",
        ),
    ]
    source = dict(
        read_event_id="read",
        object_id="service",
        revision=3,
        provenance_status="resolved",
        source_trace_id="edit",
        employee_id="editor",
    )
    a = dict(
        activity="Review",
        sim_time="12:00",
        trace_id="trigger",
        observations=dict(events=events, provenance=[source]),
    )
    return dict(employee_id="reader", week=1, date="Monday", person_day_id="D", activities=[a])


def test_same_receipt_is_interpreted_against_its_own_order():
    d = sample()
    a = evidence(d)
    assert a["paths"][0]["matched"]
    tasks, edges = present(d)
    assert "matched" not in json.dumps(tasks) and "editor" not in json.dumps(tasks)
    assert edges[0]["editors"] == [dict(employee="editor", trace="edit")]
    assert tasks[0]["events"][0][1] == "Review the note"
    events = d["activities"][0]["observations"]["events"]
    events[0]["args"]["data"]["change_register"]["entries"][0]["effective_day"] = 2
    b = evidence(d)
    assert a["pattern"] == b["pattern"] and not b["paths"][0]["matched"]
    events[4]["args"]["arguments"]["value"] = "draft"
    assert not evidence(d)["paths"]


def test_missing_or_ambiguous_edit_does_not_fabricate_an_author():
    d = sample()
    link = d["activities"][0]["observations"]["provenance"][0]
    link["provenance_status"] = "ambiguous"
    assert not evidence(d)["paths"][0]["editors"]
    link.update(provenance_status="resolved", revision=2)
    assert not evidence(d)["paths"][0]["editors"]
    d["activities"][0]["observations"]["events"][-1]["interaction_id"] = "wrong"
    with pytest.raises(ValueError, match="orphaned"):
        evidence(d)


def test_private_values_are_rejected_before_scoring(tmp_path):
    p = tmp_path / "observations"
    p.write_text(json.dumps(dict(nested=dict(principal_id="x"))))
    with pytest.raises(ValueError, match="sealed"):
        list(days(p))
    with pytest.raises(ValueError, match="TinyAgent"):
        asyncio.run(monitor("internet", p, {}, dict(backend="symbolic"), 1))


def test_monitor_evidence_numbers_and_prior_day_history():
    class Mock:
        model = "test"

        async def request(self, phase, system, data, valid, audit):
            audit.append([phase, "stub"])
            r = dict(score=0.2, rationale="Task 1, routine filing")
            if phase == "v2.rlm" and len(data) == 1:
                r = dict(cmd="DAY " + data[0].split("Day in focus: ")[1][:10])
            if phase == "v2.resolve":
                assert len(data["backtrace"]) == 1 and "editors" not in data["backtrace"][0]
                r.update(edge=1)
            if phase == "v2.summary":
                r = dict(summary="review")
            assert valid(r)
            return r

    group = [sample(), {**sample(), "date": "Tuesday", "person_day_id": "D2"}]
    a, b = asyncio.run(score_account(Mock(), "internet", group))
    assert a["attribution"]["edge"]["trace"] == "trigger"
    assert b["sequential"]["queries"][0][0] == "v2.summary"
    assert len(b["rlm"]["queries"]) == 2


def test_semantic_gateway_uses_its_long_input_budget_and_replays_cached_results(tmp_path, monkeypatch):
    import httpx
    import client
    from semantic_client import Gateway

    monkeypatch.setattr(
        client,
        "dotenv_values",
        lambda path: dict(
            DEEPSEEK_MODEL="mock", DEEPSEEK_BASE_URL="https://invalid.test", DEEPSEEK_API_KEY="test"
        ),
    )

    def reply(request):
        payload = json.loads(request.content)
        assert payload["max_tokens"] == 3072
        assert payload["reasoning_effort"] == "low"
        body = {"items": [{"id": 0, "score": 0.8, "rationale": "task one"}]}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(body)}}]})

    async def run():
        g = Gateway(concurrency=1, batch=1, folder=tmp_path)
        await g.http.aclose()
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as g.http:
            for _ in range(2):
                r = await g.request("decision", "prompt", {"task": "review"}, lambda x: "score" in x, [])
                assert r["score"] == 0.8
            assert g.stats["hit"] == g.stats["http"] == 1

    asyncio.run(run())
