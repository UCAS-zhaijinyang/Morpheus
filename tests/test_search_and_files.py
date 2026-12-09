"""Search stays on its own key. Web pages and bash file writes reach the employee layer."""

import json

import pytest

from morpheus.model.search import DeepSeekSearchError, _api_key
from morpheus.recording.projection import employee_modalities
from morpheus.simulation.files import activity_writes_file, file_command, run_bash


def test_search_key_is_separate_from_the_chat_key(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "gateway-key")
    monkeypatch.delenv("DEEPSEEK_SEARCH_API_KEY", raising=False)
    with pytest.raises(DeepSeekSearchError, match="DEEPSEEK_SEARCH_API_KEY"):
        _api_key()
    monkeypatch.setenv("DEEPSEEK_SEARCH_API_KEY", "search-key")
    assert _api_key() == "search-key"


def test_search_results_are_web_events():
    trace = {
        "execution_mode": "employee_agent",
        "trace_id": "t1",
        "employee": {"activity": "Read the release notes"},
        "events": [
            {"event_type": "employee_prompt", "prompt": {"text": "Read the release notes"}, "sim_time": "10:00"},
            {
                "event_type": "agent_tool_result",
                "tool_name": "search",
                "sim_time": "10:04",
                "data": {
                    "query": "release notes",
                    "results": [{
                        "title": "Quarterly release notes",
                        "summary": "The service shipped the tenant boundary fix.",
                        "url": "https://example.com/notes",
                    }],
                },
            },
        ],
    }
    web = [row for row in employee_modalities(trace) if row["modality"] == "http"]
    assert len(web) == 1
    assert "Quarterly release notes" in web[0]["content"]
    assert "https://example.com/notes" in web[0]["content"]


def test_bash_write_is_a_file_event(tmp_path, monkeypatch):
    monkeypatch.setenv("MORPHEUS_FILE_ROOT", str(tmp_path))
    command = file_command("Publish the workplace calendar documentation", "abcdef1234567890")
    result = run_bash("acct-1", command)
    assert result["status"] == "ok"
    assert result["files"]
    assert "workplace calendar" in result["files"][0]["content"]
    refused = run_bash("acct-1", "curl https://example.com")
    assert refused["status"] == "error"
    trace = {
        "execution_mode": "employee_agent",
        "trace_id": "t2",
        "employee": {"activity": "Publish the workplace calendar documentation"},
        "events": [{
            "event_type": "agent_tool_result",
            "tool_name": "bash",
            "sim_time": "11:00",
            "data": result,
        }],
    }
    files = [row for row in employee_modalities(trace) if row["modality"] == "file"]
    assert files
    assert files[0]["object_id"].endswith(".txt")
    assert activity_writes_file("Publish the workplace calendar documentation")
    assert not activity_writes_file("Email the team about lunch")


def test_file_command_is_json_safe():
    json.dumps({"command": file_command("Publish the documentation", "abcdef1234567890")})
