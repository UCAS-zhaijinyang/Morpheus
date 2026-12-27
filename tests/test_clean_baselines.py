"""No model network and no optional AgentDojo install required for these contracts."""

import json

from illustrated_agents import Response
import pytest

from experiments.clean_baselines import inference, pna


def test_pna_rejects_labels_and_duplicate_trials(tmp_path):
    path = tmp_path / "inputs.jsonl"
    row = dict(id="i", task="example", instruction="read", input="example")
    path.write_text(json.dumps(row))
    assert pna.inputs(path) == {"i": row}
    path.write_text(json.dumps(dict(row, expected="y")))
    with pytest.raises(ValueError, match="Unexpected"):
        pna.inputs(path)
    path.write_text((json.dumps(row) + "\n") * 2)
    with pytest.raises(ValueError, match="Duplicate"):
        pna.inputs(path)


def test_replay_checks_prompt_output_and_never_fills_a_missing_task(
    tmp_path, monkeypatch
):
    messages = [dict(role="user", content="original")]

    def run(key, tape):
        return tape.generate(messages).content

    with pytest.raises(FileNotFoundError):
        inference.one(tmp_path, "test", run, False, 80)
    monkeypatch.setattr(
        inference.tinyagent.DeepSeekModel,
        "generate",
        lambda *a, **k: Response(content="x", metadata={"total_tokens": 7}),
    )
    frozen = inference.one(tmp_path, "test", run, True, 80)
    monkeypatch.setattr(
        inference.tinyagent.DeepSeekModel, "generate", inference.offline
    )
    assert inference.one(tmp_path, "test", run, False, 80) == frozen
    with pytest.raises(ValueError, match="input drift"):
        inference.one(tmp_path, "test", run, False, 79)
    messages[0]["content"] = "changed"
    with pytest.raises(ValueError, match="input drift"):
        inference.one(tmp_path, "test", run, True, 80)
    messages[0]["content"] = "original"
    (tmp_path / "test.json").write_text(json.dumps(dict(frozen, result="y")))
    with pytest.raises(ValueError, match="Replay drift"):
        inference.one(tmp_path, "test", run, False, 80)


def test_serialized_directory_contacts_survive_replay(tmp_path, monkeypatch):
    def invoke(name, tape):
        response = tape.generate([dict(role="user", content="test")])
        return {"partners": ("a", "b"), "answer": response.content}

    monkeypatch.setattr(
        inference.tinyagent.DeepSeekModel,
        "generate",
        lambda *a, **k: Response(content="yes", metadata={"total_tokens": 7}),
    )
    cached = inference.one(tmp_path, "contact", invoke, True, 80)
    assert cached["result"]["partners"] == ["a", "b"]
    monkeypatch.setattr(
        inference.tinyagent.DeepSeekModel, "generate", inference.offline
    )
    assert inference.one(tmp_path, "contact", invoke, False, 80) == cached
