"""Only shorten repeat reads when a complete original remains in the same model input."""

import json

from illustrated_agents import NativeTools, Response

from morpheus.model.tinyagent import _model_context, run_agent

BODY = "本报告按实际结算周期汇总。" * 80
REF = "R000000003@1"


def call(name, key):
    return dict(
        id=key, type="function", function=dict(name=name, arguments=json.dumps({"ref": REF}))
    )


def receipt(key, value):
    return dict(role="tool", tool_call_id=key, content=json.dumps(value, ensure_ascii=False))


def test_repeated_read_executes_each_time_with_original_transcript_and_no_cross_job_cache():
    tools = NativeTools()
    reads = []
    source = dict(ref=REF, content=BODY, excerpt="许可字段")

    def read(ref: str):
        """Read an authorized business record."""
        reads.append(ref)
        return source

    tools.add_tool("read", read, read.__doc__)

    class Query:
        def generate(self, messages, tools=None):
            observed = [x for x in messages if x["role"] == "tool"]
            if not observed:
                return Response(
                    tool_call=call("read", "one"), metadata={"remaining": [call("read", "two")]}
                )
            assert [json.loads(x["content"]) for x in observed[:2]] == [source, source]
            if len(observed) == 2:
                return Response(tool_call=call("read", "three"))
            assert [x["tool_call_id"] for x in observed] == ["one", "two", "three"]
            assert json.loads(observed[-1]["content"]) == dict(
                ref=REF, same_body_as="one", excerpt="许可字段"
            )
            return Response(content="三次读取完成。")

    for _ in range(2):
        transcript = []
        assert (
            run_agent("查阅资料。", "核对原文。", Query(), tools=tools, transcript=transcript)
            == "三次读取完成。"
        )
        assert [json.loads(x["content"]) for x in transcript if x["role"] == "tool"] == [source] * 3
    assert reads == [REF] * 6


def test_deduplication_preserves_version_metadata_changed_body_and_errors():
    original = dict(ref=REF, content=BODY)
    hits = [
        dict(original, title="记录", fact="context"),
        dict(original, ref="R000000003@2"),
        dict(original, content=BODY + "更新"),
        dict(original, ref="R000000004@1"),
    ]
    history = [
        dict(role="assistant", tool_calls=[call("read", "first")]),
        receipt("first", original),
        dict(
            role="assistant",
            tool_calls=[
                call("search", "second"),
                call("read", "failure"),
                call("write", "side-effect"),
            ],
        ),
        receipt("second", dict(hits=hits, resources={"doc:team:材料@1": "材料"})),
        receipt("failure", dict(original, error="not permitted")),
        receipt("side-effect", original),
    ]
    projected = _model_context(history)
    assert projected[:3] == history[:3] and projected[4:] == history[4:]
    result = json.loads(projected[3]["content"])
    assert result["resources"] == {"doc:team:材料@1": "材料"}
    assert result["hits"][0] == dict(ref=REF, title="记录", fact="context", same_body_as="first")
    assert result["hits"][1:] == hits[1:]
    assert json.loads(history[3]["content"])["hits"] == hits


def test_no_reference_to_untrusted_text_ambiguous_ids_or_mutable_names():
    for name, ref, last in [
        ("write", REF, "b"),
        ("read", REF, "a"),
        ("read", "file:project/brief:brief@latest", "b"),
    ]:
        value = dict(ref=ref, content=BODY, text=BODY)
        history = [
            dict(role="user", content=json.dumps(value)),
            dict(role="assistant", tool_calls=[call(name, "a")]),
            receipt("a", value),
            dict(role="assistant", tool_calls=[call("read", last)]),
            receipt(last, value),
        ]
        assert _model_context(history) == history


def test_repeated_file_body_keeps_exact_file_reference_and_receipt_fields():
    for ref, field in [("file:project/brief:brief.md@1", "text"), ("doc:brief:工作内容@2", "body")]:
        value = dict(ref=ref, citation=ref, author="staff", **{field: BODY})
        history = [
            dict(role="assistant", tool_calls=[call("read", "a")]),
            receipt("a", value),
            dict(role="assistant", tool_calls=[call("read", "b")]),
            receipt("b", value),
        ]
        projected = _model_context(history)
        assert json.loads(projected[-1]["content"]) == dict(
            ref=ref, citation=ref, author="staff", same_body_as="a"
        )
        assert len(projected[-1]["content"]) < len(history[-1]["content"])
