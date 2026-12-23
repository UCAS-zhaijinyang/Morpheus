"""Correctable schema errors must leave the original calls and business state intact."""

import json

import pytest

from morpheus.enterprise.audit import Session
from morpheus.enterprise.batch import Buffer
from morpheus.enterprise.planning import Slot
from morpheus.enterprise.services import MAX_TEXT, RESOURCE_LOOKUPS, Company
from morpheus.enterprise.tools import LOOKUPS, EnterpriseTools
from morpheus.enterprise.workspace import Workspace


@pytest.fixture
def tools():
    company = Company(
        "finance",
        [dict(id=user, department="team", head="L") for user in ("L", "B")],
    )
    slot = Slot("L", 1, "Monday", 0, "10:00", "Review the report.", 0)
    return EnterpriseTools(
        Session(company, slot, Buffer(0), "D0T0"), Workspace(company)
    )


def test_empty_lookup_schema_and_correction_are_explicit(tools):
    schemas = {s["function"]["name"]: s["function"] for s in tools.schemas}
    for name, (_, fields) in LOOKUPS.items():
        if not fields:
            assert "Pass {}" in schemas[name]["description"]
            if name in RESOURCE_LOOKUPS:
                schema = schemas[name]["parameters"]
                assert not schema["required"] and not schema["additionalProperties"]
                assert set(schema["properties"]) == {"resource"}
                assert schema["properties"]["resource"]["type"] == "string"
                continue
            assert schemas[name]["parameters"] == {
                "type": "object",
                "properties": {},
                "required": [],
                "additionalProperties": False,
            }
    for i, field in enumerate(("query", "employee")):
        result = tools.invoke("lookup_directory", {field: "private-input"})
        wire = json.loads(tools.observation(result)[1])
        assert wire["status"] == "invalid_arguments"
        assert "Pass {}" in wire["argument_error"]
        assert "private-input" not in str(wire)
        assert not tools.begin_turn() and tools.idle_batches == i
    assert not tools.workspace.memory and not tools.session.effects
    assert tools.invoke("lookup_directory", {})["project_lead"] == "L"
    assert tools.calls == 3


def test_mail_length_feedback_has_no_delivery_or_implicit_truncation(tools):
    company = tools.company
    report = next(a for a in company.assets.values() if a.kind == "report")
    args = dict(resource=report.id, recipient="B")
    schema = next(
        s["function"] for s in tools.schemas if s["function"]["name"] == "send_mail"
    )
    body = schema["parameters"]["properties"]["text"]
    assert body["maxLength"] == MAX_TEXT
    assert f"{MAX_TEXT} characters" in body["description"]
    for i, length in enumerate((4400, 4110)):
        text = "新" * length
        result = tools.invoke("send_mail", dict(args, text=text))
        wire = json.loads(tools.observation(result)[1])
        assert wire["status"] == "invalid_arguments" and wire["argument"] == "text"
        assert wire["actual_length"] == length and wire["max_length"] == MAX_TEXT
        assert "No mail sent" in wire["argument_error"] and "新" not in str(wire)
        assert not tools.begin_turn() and tools.idle_batches == i
        assert not company.mail and not tools.workspace.memory
        assert company.state_revision == 0 and not tools.session.effects[-1]["executed"]
        call = next(e for e in reversed(tools.session.events) if e["action"] == "call")
        assert call["data"]["arguments"]["text"] == text
    corrected = "新" * MAX_TEXT
    receipt = tools.invoke("send_mail", dict(args, text=corrected))
    assert receipt["changed"] and tools.calls == 3
    (message,) = company.mail["B"]
    assert message["message"] == corrected and message["content"] == report.content


def test_bad_filter_points_to_the_existing_unfiltered_directory(tools):
    tools.invoke("lookup_directory", {})
    prior = tools.last_result
    result = tools.invoke("lookup_directory", {"employee": "B"})
    assert result["status"] == "invalid_arguments"
    assert result["previous_result"] == prior
    wire = json.loads(tools.observation(result)[1])
    assert "Use previous_result" in wire["argument_error"]
    assert wire["previous_result"] == "D0T0/call/1/result"
    assert tools.calls == 2 and not tools.workspace.memory


def test_repeated_bad_inputs_do_not_keep_the_loop_alive(tools):
    for i, field in enumerate(("query", "employee", "member")):
        tools.invoke("lookup_directory", {field: "B"})
        assert tools.begin_turn() is (i == 2)
    assert tools.calls == 3 and not tools.lookups
