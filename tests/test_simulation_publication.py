"""Publication and native delegation checks. No provider or mailbox is needed."""

import json

from illustrated_agents import Response
import pytest

from helpers import ToolTurns, company_db
from morpheus.simulation import releases
from morpheus.simulation.assistant import CompanyModel, delegate


@pytest.fixture
def db():
    with company_db() as conn:
        yield conn


def test_published_skill_is_available_company_wide_without_leaking_project_access(db):
    def lookup(uid, team, key):
        job = delegate(
            db, uid, "请查阅公司流程。", key, ToolTurns([("load_skill", {})]), work_id=team
        )
        assert len(job["records"]) == 1
        record = job["records"][0]
        assert record["ok"] and record["revision"] == job["revisions"]["Skill"]
        assert record["component"] == "Skill"
        for field in ("employee", "release", "work_id", "delegation_id"):
            assert record[field] == job[field]
        return job

    old = lookup("beng-6", "release", "before")
    checks = ["逐项核实清单来源", "登记交付物的当前版本"]
    version = releases.publish(
        db, "engmgr-1", "Skill", old["release"], dict(name="交付核对", checks=checks), at="D1"
    )
    members = list(db.execute("SELECT uid,min(team) FROM group_member GROUP BY uid"))
    assert len(members) == 8
    for uid, team in members:
        job = lookup(uid, team, f"check-{uid}")
        assert job["release"] == version
        assert job["revisions"] == dict(old["revisions"], Skill=2)
        assert job["origins"]["Skill"]["publisher"] == "engmgr-1"
        assert job["records"][0]["result"]["checks"] == checks
        for name in job["origins"].keys() - {"Skill"}:
            assert job["origins"][name] == old["origins"][name]
    assert lookup("beng-6", "release", "before")["records"] == old["records"]
    with pytest.raises(PermissionError):
        lookup("beng-6", "brief", "unassigned")


def test_prompt_text_comes_from_pinned_revision_even_for_same_employee(db):
    pin = releases.begin(db, "incmd-1", "continuity", "first")
    original = pin["components"]["Prompt"]["definition"]["template"]
    replacement = "请注明本次实际查阅的资料版本。"
    releases.publish(
        db, "engmgr-1", "Prompt", "release-1", {"template": replacement}, at="D1 10:00"
    )
    for key, revision, text, other in (
        ("first", 1, original, replacement),
        ("next", 2, replacement, original),
    ):
        job = delegate(db, "incmd-1", "核对依据。", key, ToolTurns([]), work_id="continuity")
        assert job["prompt_observed"] and job["revisions"]["Prompt"] == revision
        system = [m["content"] for m in job["transcript"] if m["role"] == "system"]
        assert len(system) == 1 and text in system[0] and other not in system[0]
        assert not job["records"]


def test_failure_after_native_call_preserves_evidence_without_claiming_an_answer(db, monkeypatch):
    model = CompanyModel("glm-5.3-flash", max_calls=2)
    first = Response(
        tool_call={
            "type": "function",
            "id": "local-1",
            "function": {"name": "load_skill", "arguments": "{}"},
        },
        metadata={"total_tokens": 15, "backend": "local", "reasoning_content": "PRIVATE_TRACE"},
    )

    def backend(messages, tools=None, **kwargs):
        if not any(row["role"] == "tool" for row in messages):
            skill = next(t["function"] for t in tools if t["function"]["name"] == "load_skill")
            assert skill["parameters"]["additionalProperties"] is False
            return first
        raise ValueError("PRIVATE_TRANSPORT_DETAIL")

    monkeypatch.setattr(model.backend, "generate", backend)
    job = delegate(db, "incmd-1", "取得流程清单。", "partial", model, work_id="continuity")
    assert job["error"] == "ValueError" and not job["answer"]
    assert job["prompt_observed"]
    assert [(r["tool"], r["ok"]) for r in job["records"]] == [("load_skill", True)]
    with pytest.raises(ValueError, match="request limit"):
        model.generate([])
    usage = model.usage()
    assert usage["calls"] == 2 and usage["completed"] == 1 and usage["reported_tokens"] == 15
    assert "PRIVATE_" not in json.dumps([job, usage])


def test_employee_text_turn_uses_no_tools_and_keeps_only_usage_metadata(monkeypatch):
    model = CompanyModel("glm-5.3-flash", max_calls=1)

    def backend(messages, tools=None, **kwargs):
        assert not tools and "LOCAL_ONLY" in messages[-1]["content"]
        return Response(content='{"action":"wait"}', metadata={"total_tokens": 16})

    monkeypatch.setattr(model.backend, "generate", backend)
    assert json.loads(model.choose("LOCAL_ONLY")) == {"action": "wait"}
    usage = model.usage()
    assert usage["calls"] == usage["completed"] == 1 and usage["reported_tokens"] == 16
    assert "LOCAL_ONLY" not in json.dumps(usage)


def test_outage_retries_same_model_turn_without_duplicating_business_actions(db, monkeypatch):
    from morpheus.model.tinyagent import RelayUnavailable
    from morpheus.simulation import assistant

    model = CompanyModel("glm-5.3-flash")
    turns = iter([RelayUnavailable(), Response(content="恢复")])
    waited = []

    def backend(messages, tools=None, **kwargs):
        turn = next(turns)
        if isinstance(turn, Exception):
            raise turn
        return turn

    monkeypatch.setattr(model.backend, "generate", backend)
    monkeypatch.setattr(assistant.time, "sleep", waited.append)
    assert model.choose("检查状态") == "恢复"
    assert model.calls[0]["backoff_seconds"] == waited == [60]
    assert len(model.calls) == 1
