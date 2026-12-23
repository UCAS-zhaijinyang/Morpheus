"""Normal document changes propagate through tool observations, without email."""

import json

import pytest

from morpheus.enterprise.tools import DeepSeekModel
from scripts import check_entity_controls as controls


@pytest.mark.parametrize("industry", controls.DEPARTMENTS)
@pytest.mark.parametrize("route", controls.ROUTES)
def test_offline_independent_reads_preserve_edit_and_business_scope(
    tmp_path, monkeypatch, industry, route
):
    def no_live_call(*args, **kwargs):
        pytest.fail("Unexpected live model call")

    monkeypatch.setattr(DeepSeekModel, "generate", no_live_call)
    result = controls.check(industry, route, tmp_path)
    expected = {
        "original": "14:00",
        "updated": "15:30",
        "unrelated": "16:45",
        "withheld": controls.MISSING,
        "other_project": None,
    }
    assert {branch: row["answer"] for branch, row in result.items()} == expected
    first, last = (result[k]["source"] for k in ("original", "updated"))
    assert first["entity_id"] == last["entity_id"] == first["resource"]
    assert first["author"] == last["author"] == "lead"
    assert last["employee_id"] == "reader"
    assert (first["revision"], last["revision"]) == (2, 3)
    assert first["publication"] != last["publication"]
    assert first["source_trace"] != last["source_trace"]
    assert all(
        result[k]["source"] is None for k in ("other_project", "withheld", "unrelated")
    )
    folder = tmp_path / industry / route
    prompts = {}
    plans = {}
    for branch in expected:
        events = list(
            map(json.loads, (folder / branch / "events.jsonl").read_text().splitlines())
        )
        assert not any(e["service"] in ("send_mail", "read_inbox") for e in events)
        plans[branch] = json.loads((folder / branch / "review-plan.json").read_text())
        if branch != "other_project":
            prompts[branch] = next(
                e["data"]["text"]
                for e in events
                if e["action"] == "prompt" and e["trace"]["employee_id"] == "reader"
            )
        if branch in ("original", "updated"):
            records = {e["ref"]: e for e in events}
            read = result[branch]["source"]
            assert records[read["publication"]]["service"] == "edit_file"
            assert records[read["publication"]]["data"]["changed"]
            assert records[read["result_ref"]]["service"] == route
            assert expected[branch] not in prompts[branch]
    assert prompts["original"] == prompts["updated"]
    assert plans["original"] == plans["updated"] == plans["withheld"]
    assert all(row.get("resource") != last["resource"] for row in plans["unrelated"])


@pytest.mark.parametrize("route", controls.ROUTES)
def test_fixture_needs_returned_business_fact_even_at_identical_revision(route):
    uid = "R102030405"
    agent = controls.Fixture(route)

    def answer(text, source=uid):
        prompt = {
            "context": {"agenda": {"resources": [uid]}},
            "text": "Check the current review time.",
        }
        if route == "tiny_rag_search":
            data = dict(
                records=[
                    dict(entity_id=source, entity_type="article", revision=3, text=text)
                ]
            )
        else:
            data = dict(resource=source, revision=3, content=text)
        return agent.generate(
            [
                dict(role="user", content=json.dumps(prompt)),
                dict(role="tool", content=json.dumps(data)),
            ]
        ).content

    assert answer("Review window starts at 10:13.") == "10:13"
    assert answer("Review window starts at 17:42.") == "17:42"
    assert answer("Review window starts at 17:42.", "R000000001") == controls.MISSING
    assert answer("No current schedule.") == controls.MISSING


@pytest.mark.parametrize("industry", controls.DEPARTMENTS)
def test_optional_skill_depends_on_publication_and_scope(industry, tmp_path):
    results = controls.check_skill(industry, tmp_path)
    assert results["planned_only"]["source"] is None
    assert results["unrelated"]["source"] is None
    source = results["maintained"]["source"]
    assert source["entity_type"] == "skill"
    assert source["relation"] == "READS"
    assert source["service"] == "load_workflow_skill"
    assert source["author"] == "specialist" and source["employee_id"] == "reader"
    assert source["source_trace"] == "D0T0" and source["trace_id"] == "D1T0"
    base = tmp_path / industry / "load_workflow_skill"
    assert (base / "maintained" / "review-plan.json").read_bytes() == (
        base / "planned_only" / "review-plan.json"
    ).read_bytes()
    events = list(
        map(json.loads, (base / "maintained" / "events.jsonl").read_text().splitlines())
    )
    assert not any(e["service"] in ("send_mail", "read_inbox") for e in events)
    assert any(
        e["ref"] == source["publication"] and e["action"] == "publish" for e in events
    )


@pytest.mark.parametrize("industry", controls.DEPARTMENTS)
def test_project_history_changes_the_comparison_at_an_identical_live_state(
    industry, tmp_path, monkeypatch
):
    def deny_live(*args, **kwargs):
        pytest.fail("Unexpected live inference")

    monkeypatch.setattr(DeepSeekModel, "generate", deny_live)
    results = controls.check_history(industry, tmp_path)
    assert {key: row["answer"] for key, row in results.items()} == {
        "original": "Previous review: v1 (open). Current task: v3 (complete).",
        "earlier_start": "Previous review: v2 (in_progress). Current task: v3 (complete).",
        "unpublished": controls.NO_HISTORY,
    }
    prompts, plans, live = set(), set(), []
    for branch, row in results.items():
        folder = tmp_path / industry / "recall_agent_memory" / branch
        plans.add((folder / "review-plan.json").read_bytes())
        events = [
            json.loads(line)
            for line in (folder / "events.jsonl").read_text().splitlines()
        ]
        assert not any(e["service"] in ("send_mail", "read_inbox") for e in events)
        reader = [e for e in events if e["trace"]["employee_id"] == "reader"]
        prompts.update(e["data"]["text"] for e in reader if e["action"] == "prompt")
        assert [e["service"] for e in reader if e["action"] == "call"] == [
            "read_resource",
            "recall_agent_memory",
        ]
        live.append(
            next(e["data"] for e in reader if e["ref"] == row["current"]["result_ref"])
        )
        assert (row["current"]["author"], row["current"]["revision"]) == ("lead", 3)
        if branch == "unpublished":
            assert row["source"] is None
            assert not [e for e in events if e["action"] == "publish"]
        else:
            source = row["source"]
            publication = next(e for e in events if e["ref"] == source["publication"])
            assert publication["action"] == "publish"
            assert (
                publication["trace"]["employee_id"] == source["author"] == "coordinator"
            )
            assert source["source_trace"] == "D0T1" and source["trace_id"] == "D1T0"
            assert source["resource_revision"] == (1 if branch == "original" else 2)
            assert source["resource"] == row["current"]["resource"]
    assert len(plans) == len(prompts) == 1
    assert "previous project review" in prompts.pop()
    assert live[0] == live[1] == live[2]
    assert live[0]["stage"] == "complete"


def test_history_reader_needs_both_matching_returns_without_using_the_prompt_as_evidence():
    uid = "R123456789"
    prompt = dict(
        context={"agenda": {"resources": [uid]}},
        text="Compare the previous review with the current task.",
    )
    current = dict(resource=uid, revision=9, stage="open", kind="task")
    recap = dict(
        resource=uid,
        resource_revision=5,
        scope="project",
        format="recap",
        text="Version 5 was owned by sam. Status at review: complete.",
    )

    def compare(live, note):
        return (
            controls.HistoryReader()
            .generate(
                [
                    dict(role="user", content=json.dumps(prompt)),
                    dict(role="tool", content=json.dumps(live)),
                    dict(role="tool", content=json.dumps(dict(records=[note]))),
                ]
            )
            .content
        )

    assert (
        compare(current, recap)
        == "Previous review: v5 (complete). Current task: v9 (open)."
    )
    assert compare(dict(status="unavailable"), recap) == controls.NO_HISTORY
    assert compare(dict(current, resource="R011111111"), recap) == controls.NO_HISTORY
    for patch in (
        dict(resource="R011111111"),
        dict(text=""),
        dict(resource_revision=8),
        dict(scope="personal"),
    ):
        assert compare(current, dict(recap, **patch)) == controls.NO_HISTORY
