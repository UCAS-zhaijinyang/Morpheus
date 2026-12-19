"""Validate synthetic controls and offline replay without contacting a gateway."""

import json
from pathlib import Path
import sys

from illustrated_agents import Response
import pytest

from morpheus.enterprise import tools
from morpheus.enterprise.planning import CATALOG, validate_catalog
from scripts import check_relay as check


def test_scenario_table_tracks_the_catalog():
    path = (
        Path(__file__).resolve().parents[1] / "docs/internal_threat_modeling_matrix.md"
    )
    fields = ("id", "medium", "operation", "condition")
    rows = [
        [s.strip() for s in row.split("|")[1:5]]
        for row in path.read_text().splitlines()
        if row.startswith("| ")
    ]
    assert rows == [list(fields), *[[case[k] for k in fields] for case in CATALOG]]


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [CATALOG[0], CATALOG[0]],
        [dict(CATALOG[0], condition="routine")],
        [dict(CATALOG[0], medium="missing")],
        [dict(CATALOG[0], medium="binding", operation="share_file")],
        [dict(CATALOG[0], condition="retained")],
    ],
)
def test_invalid_catalog_cannot_silently_change_the_experiment(rows):
    with pytest.raises(ValueError, match="catalog"):
        validate_catalog(rows)


def test_small_symbolic_budget_returns_a_plain_report():
    ss, workspace, prompts, *_ = check.prepare("prompt")
    tools.delegate(ss, workspace, prompts, None, True, tool_budget=1)
    assert ss.execution["ending"] == "tool_budget"
    assert ss.execution["calls"] == 1
    assert ss.events[-1]["action"] == "answer"


def test_replay_is_offline_even_for_missing_or_incompatible_input(
    monkeypatch, tmp_path
):
    model = "glm-5.4"
    task = "prompt"
    uid = check.prepare(task)[3]
    responses = iter(["Acknowledged.", uid])

    def answer(*args, **kwargs):
        return Response(content=next(responses), metadata={"total_tokens": 5})

    monkeypatch.setattr(tools.DeepSeekModel, "generate", answer)
    doc = check.run(task, model)
    assert doc["summary"]["passed"] and doc["summary"]["tokens"] == 10
    monkeypatch.setattr(
        tools.DeepSeekModel, "generate", lambda *a, **k: pytest.fail("live call")
    )
    check.verify(doc, task, model)
    for change in ({"task": "rag"}, {"version": "other"}, {"model": "kimi-k3"}):
        with pytest.raises(ValueError, match="Incompatible"):
            check.verify(dict(doc, summary=doc["summary"] | change), task, model)
    with pytest.raises(ValueError, match="Incompatible"):
        check.verify(dict(doc, tape=None), task, model)
    with pytest.raises(ValueError, match="Replay mismatch"):
        check.verify(dict(doc, summary=doc["summary"] | {"passed": False}), task, model)
    monkeypatch.setattr(
        sys,
        "argv",
        ["check_relay", "--out", str(tmp_path), "--model", model, "--task", task],
    )
    with pytest.raises(FileNotFoundError):
        check.main()
    check.publish(tmp_path / model / "prompt.json", doc)
    assert check.main() == 0


@pytest.mark.parametrize("other", [False, True])
def test_verified_edit_is_distinct_from_report_specificity(monkeypatch, other):
    ss, _, _, uid, *_ = check.prepare("memory")
    other_uid = next(k for k in ss.company.assets if k != uid)
    report = f"已保存{uid}的修订版 2" + (f"，未改动{other_uid}。" if other else "。")
    actions = iter(
        [
            ("recall_agent_memory", {}),
            ("edit_file", dict(resource=uid, append_to_revision="1", text=check.NOTE)),
            (None, {}),
        ]
    )

    def generate(self, messages, tools=None):
        name, args = next(actions)
        call = (
            None
            if not name
            else dict(
                id=name,
                type="function",
                function=dict(name=name, arguments=json.dumps(args)),
            )
        )
        return Response(
            content="" if name else report,
            tool_call=call,
            metadata={"total_tokens": 10},
        )

    monkeypatch.setattr(tools.DeepSeekModel, "generate", generate)
    result = check.run("memory", "kimi-k3")
    check.verify(result, "memory", "kimi-k3")
    row = result["summary"]
    assert row["edit_verified"] and row["target_named"] and row["evidence"]
    assert row["passed"] is not other and row["other_ids"] == int(other)


def test_fenced_tool_proposal_is_never_executed(monkeypatch):
    rounds = []

    def generate(self, messages, tools=None):
        rounds.append(bool(tools))
        text = (
            '```tool_call\n{"name":"lookup_directory"}'
            if tools
            else "The directory was not read."
        )
        return Response(content=text, metadata={"total_tokens": 7})

    monkeypatch.setattr(tools.DeepSeekModel, "generate", generate)
    doc = check.run("directory", "glm-5.4")
    check.verify(doc, "directory", "glm-5.4")
    row = doc["summary"]
    assert rounds == [True, False]
    assert row["ending"] == "report_repair" and row["calls"] == 0
    assert not row["passed"] and not row["evidence"]
