"""Enterprise audit records carry observable identities independently of labels."""

import json
from types import SimpleNamespace

import pytest

from morpheus.enterprise.audit import Session, tag
from morpheus.enterprise.planning import Slot
from morpheus.recording import EntityTag, StateLabel, TraceTag


def test_shared_entity_joins_distinct_employee_traces_by_version():
    company = SimpleNamespace(
        industry="ai",
        agenda=None,
        people={x: {"department": "Research"} for x in ("a", "b")},
    )
    output = SimpleNamespace(counter=0)

    def activity(user, index):
        return Session(
            company,
            Slot(user, 2, "Monday", index, "11:00", "Review", 0),
            output,
            "trace-" + user,
        )

    editor, reader = activity("a", 0), activity("b", 1)
    first = tag("note1", "article", 2)
    editor.emit("employee", "publish", first, {"text": "test"})
    reader.emit(
        "tiny_rag_search",
        "read",
        tag("note1", "article", 2),
        {"text": "test"},
        call="c1",
    )
    published, consumed = editor.events[-1], reader.events[-1]
    assert published["entity"] == consumed["entity"] != tag("note1", "article", 3)
    assert published["trace"]["employee_id"] == "a"
    assert consumed["trace"]["employee_id"] == "b"
    assert consumed["trace"]["agent_id"] == "agent/b"
    assert consumed["trace"]["call_id"] == "c1"
    assert published["trace"]["trace_id"] != consumed["trace"]["trace_id"]
    assert "threat" not in json.dumps(editor.events + reader.events)
    assert (
        StateLabel(behavior="abnormal", threat="executed").to_dict()["threat"]
        == "executed"
    )


def test_serializable_tags_retain_source_links():
    entity = EntityTag("doc", "article", revision=2, source_entity_id="draft")
    assert entity.to_dict()["source_entity_ids"] == ["draft"]
    assert entity.to_dict()["entity_revision"] == 2
    trace = TraceTag(trace_id="t", source_trace_ids=["write"], causal_edge_ids=["edge"])
    assert json.loads(json.dumps(trace.to_dict()))["causal_edge_ids"] == ["edge"]
    assert trace.to_dict()["source_trace_ids"] == ["write"]


@pytest.mark.parametrize("args", [("", "file"), ("doc", " "), (None, "file")])
def test_entity_rejects_missing_identity(args):
    with pytest.raises(ValueError):
        EntityTag(*args)


@pytest.mark.parametrize("values", [{"threat": "unknown"}, {"behavior": "invalid"}])
def test_state_rejects_unknown_values(values):
    with pytest.raises(ValueError):
        StateLabel(**values)
