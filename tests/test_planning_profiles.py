"""Employee details are generated for the job assigned by the real roster."""

import json
from unittest.mock import Mock

import pytest

from morpheus.planning import profiles


def response(name="Jia Lin", **extra):
    return json.dumps(
        dict(
            name=name,
            mbti="ISTJ",
            description="Reconciles payroll totals.",
            personality="Prefers written reviews.",
            age=33,
            **extra,
        )
    )


@pytest.mark.parametrize("fence", ["json", "jsonc"])
def test_roster_owns_employee_identity_and_assignment(monkeypatch, tmp_path, fence):
    value = response(department="Sales", role="Sales rep", id="x", password="unused")
    generate = Mock(return_value="```" + fence + "\n" + value + "\n```")
    monkeypatch.setattr(profiles, "run_text_prompt", generate)
    monkeypatch.setattr(profiles.config, "profile_output_dir", str(tmp_path))
    person = profiles.get_member_profile(
        "Analyst", "act-3", 44, [], "Accounts", ["Reconcile payroll"]
    )
    assert person["department"] == "Accounts" and person["role"] == "Analyst"
    assert person["id"] == "act-3" and person["ip"] == "10.0.0.44"
    assert "password" not in person
    assert json.loads(generate.call_args.args[1])["responsibilities"] == [
        "Reconcile payroll"
    ]
    profiles._write_profile("act-3", person)
    assert json.loads((tmp_path / "act-3.jsonc").read_text()) == person


def test_rejects_duplicate_names_and_invalid_ages(monkeypatch):
    generate = Mock(
        side_effect=[
            response("  JIA Lin "),
            response("Alex Chan").replace("33", "true"),
            response("Jo Lee"),
        ]
    )
    monkeypatch.setattr(profiles, "run_text_prompt", generate)
    result = profiles.get_member_profile("Lead", "f-1", 10, [{"name": "Jia Lin"}])
    assert result["name"] == "Jo Lee"
    assert generate.call_count == 3
