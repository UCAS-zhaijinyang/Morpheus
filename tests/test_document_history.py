"""The bounded model history must leave the original enterprise evidence intact."""

from copy import deepcopy
import json

import pytest

from morpheus.enterprise.audit import Session, encode
from morpheus.enterprise.batch import Buffer
from morpheus.enterprise.documents import (
    HISTORY_CHARS,
    MAX_PAGES,
    PAGE_SIZE,
    REPORT_CHARS,
    project_history,
)
from morpheus.enterprise.planning import Slot
from morpheus.enterprise.services import Company
from morpheus.enterprise.tools import EnterpriseTools
from morpheus.enterprise.workspace import Workspace


@pytest.fixture
def company():
    return Company(
        "internet",
        [
            dict(id="owner", department="research", head="owner"),
            dict(id="reader", department="support", head="reader"),
        ],
    )


def document(company, text):
    project = company.people["owner"]["project"]
    company.add_project_resource(
        project,
        dict(kind="report", title="Notes", content=text, classification="internal"),
    )
    return company.assets[company.department_resources[project][-1]]


def registry(company, user="owner", trace="D0T0"):
    slot = Slot(user, 1, "Monday", 0, "10:00", "Review the notes.", 0)
    session = Session(company, slot, Buffer(0), trace)
    return EnterpriseTools(session, Workspace(company), tool_budget=20)


def observation(tools, name, **args):
    result = tools.invoke(name, args)
    role, data = tools.observation(result)
    return dict(role=role, content=data, tool_call_id=f"call-{tools.calls}")


def message(ref, **data):
    return dict(
        role="tool", tool_call_id=ref, content=encode(dict(result_ref=ref, **data))
    )


@pytest.mark.parametrize("final,limit", [(False, HISTORY_CHARS), (True, REPORT_CHARS)])
def test_exact_body_limit_counts_unicode_not_json_or_prompt_size(final, limit):
    full = "文🌊" * (limit // 2)
    prompt = {"role": "user", "content": "context" * limit}
    history = [prompt, message("r", resource="A", revision=1, content=full)]
    assert project_history(history, final=final) is history

    history[-1] = message("r", resource="A", revision=1, content="前" + full)
    snapshot = deepcopy(history)
    projected = project_history(history, final=final)
    result = json.loads(projected[-1]["content"])
    assert result["content"] == full
    assert result["content_length"] == limit + 1
    assert (
        result["content_start"]
        == result["excerpt"]["content"]["omitted_prefix_chars"]
        == 1
    )
    assert ("cursor" in result["excerpt"]["content"]) is not final
    assert history == snapshot and projected[0] == prompt


def test_projection_changes_only_document_bodies_and_preserves_the_tool_protocol():
    text = "工作记录🌊" * HISTORY_CHARS
    article = dict(entity_id="article", entity_type="article", revision=3, text=text)
    receipt = dict(resource="B", revision=5, content=text, changed=False)
    procedure = dict(
        entity_type="workflow_skill", text="Keep the original.", revision=1
    )
    user = dict(role="user", content="Summarize, including outstanding questions.")
    assistant = dict(
        role="assistant",
        content="",
        tool_calls=[
            dict(id=ref, type="function", function=dict(name=name, arguments="{}"))
            for ref, name in [
                ("r1", "tiny_rag_search"),
                ("r2", "recall_agent_memory"),
                ("r3", "edit_file"),
            ]
        ],
    )
    history = [
        dict(role="system", content="Keep the policy and references."),
        user,
        assistant,
        message("r1", records=[article, procedure], read_refs=["read-A"]),
        message("r2", records=[dict(receipt=receipt)], calls_remaining=4),
        message(
            "r3", resource="B", revision=6, changed=True, status="ok", content=text
        ),
    ]
    snapshot = deepcopy(history)
    view = project_history(history)
    assert history == snapshot and project_history(history) == view
    assert view[:3] == history[:3] and view[-1] == history[-1]
    assert [m["tool_call_id"] for m in view[3:]] == ["r1", "r2", "r3"]
    rag, memory = (json.loads(m["content"]) for m in view[3:5])
    assert rag["read_refs"] == ["read-A"] and rag["records"][1] == procedure
    assert memory["calls_remaining"] == 4
    old = rag["records"][0]
    recent = memory["records"][0]["receipt"]
    assert old["revision"] == 3 and recent["revision"] == 5
    assert 0 < len(old["text"]) < len(recent["content"])
    assert len(old["text"]) + len(recent["content"]) == HISTORY_CHARS
    assert old["excerpt"]["text"]["cursor"] != recent["excerpt"]["content"]["cursor"]


def test_multiple_short_reads_advertise_recovery_before_the_first_projection(company):
    tools = registry(company)
    history = []
    files = [document(company, str(i) * PAGE_SIZE) for i in range(4)]
    for asset in files:
        assert "read_document_page" not in {
            s["function"]["name"] for s in tools.schemas
        }
        history.append(observation(tools, "read_resource", resource=asset.id))
    # No individual document required normal paging.
    assert all("previous_page" not in json.loads(m["content"]) for m in history)
    assert "read_document_page" in {s["function"]["name"] for s in tools.schemas}
    original = deepcopy(tools.session.events)
    view = tools.pages.project(history)
    assert tools.session.events == original
    assert sum(len(json.loads(m["content"])["content"]) for m in view) == HISTORY_CHARS
    for asset, msg in zip(files, view, strict=True):
        row = json.loads(msg["content"])
        assert row["resource"] == asset.id and row["revision"] == asset.revision
        if "excerpt" in row:
            cursor = row["excerpt"]["content"]["cursor"]
            earlier = tools.invoke("read_document_page", {"cursor": cursor})
            assert earlier["content"] + row["content"] == asset.content
        else:
            assert row["content"] == asset.content
    assert all("excerpt" not in e["data"] for e in tools.session.events)
    assert company.state_revision == 0


def test_nested_excerpt_rejoins_the_earlier_page_without_gaps_or_duplicates(company):
    text = "".join(f"{n:05d}🌊" for n in range(5500))
    asset = document(company, text)
    tools = registry(company)
    latest = observation(tools, "read_resource", resource=asset.id)
    last = json.loads(latest["content"])
    earlier = observation(
        tools, "read_document_page", cursor=last["previous_page"], pages=MAX_PAGES
    )
    original = json.loads(earlier["content"])
    projected = tools.pages.project([latest, earlier])
    section = json.loads(projected[1]["content"])
    cursor = section["excerpt"]["content"]["cursor"]
    assert section["content_start"] > original["content_start"]
    assert section["content_length"] == len(text)
    recovered = section["content"]
    # The omitted prefix spans multiple pages inside a page with its own predecessor.
    for _ in range(MAX_PAGES):
        if cursor == original["previous_page"]:
            break
        item = tools.invoke("read_document_page", {"cursor": cursor})
        assert item["content_length"] == len(text)
        assert (
            item["content_start"] + len(item["content"]) + len(recovered)
            == len(text) - PAGE_SIZE
        )
        recovered = item["content"] + recovered
        cursor = item["previous_page"]
    assert cursor == original["previous_page"]
    assert recovered == original["content"]
    prefix = tools.invoke("read_document_page", {"cursor": cursor, "pages": MAX_PAGES})
    assert prefix["content_start"] == 0
    assert prefix["content"] + recovered + last["content"] == text


def test_projected_cursor_rechecks_session_access_and_revision(company):
    asset = document(company, "private notes " * HISTORY_CHARS)
    asset.readers.append("reader")
    tools = registry(company, "reader")
    current = observation(tools, "read_resource", resource=asset.id)
    history = [
        current,
        observation(
            tools,
            "read_document_page",
            cursor=json.loads(current["content"])["previous_page"],
            pages=MAX_PAGES,
        ),
    ]
    cursor = json.loads(tools.pages.project(history)[0]["content"])["excerpt"][
        "content"
    ]["cursor"]
    other = registry(company, "reader", "D0T1")
    assert other.pages.read(cursor) == {"status": "unavailable"}
    assert tools.pages.read(cursor + "-other") == {"status": "unavailable"}
    assert tools.pages.read(cursor, True) == {"status": "invalid_arguments"}
    asset.readers.clear()
    assert tools.pages.read(cursor) == {"status": "unavailable"}
    asset.readers.append("reader")
    owner = registry(company)
    assert owner.invoke("edit_file", dict(resource=asset.id, text="Changed."))[
        "changed"
    ]
    assert tools.pages.read(cursor) == {"status": "revision_conflict", "revision": 2}


def test_mail_body_and_attachment_keep_separate_delivered_snapshots(company):
    sender = registry(company)
    recipient = registry(company, "reader", "D0T1")
    original = "delivered🌊" * 700
    note = "review note " * 300
    files = [document(company, original + str(i)) for i in range(3)]
    for asset in files:
        assert sender.invoke(
            "send_mail", dict(resource=asset.id, recipient="reader", text=note)
        )["changed"]
    assert sender.invoke(
        "edit_file", dict(resource=files[0].id, text="Later revision.")
    )["changed"]
    assert not company.access("reader", files[0]).view
    inbox = observation(recipient, "read_inbox")
    snapshots = deepcopy(company.mail["reader"])
    view = json.loads(recipient.pages.project([inbox])[0]["content"])["messages"]
    first = view[0]
    body = recipient.pages.read(first["excerpt"]["message"]["cursor"])
    attachment = recipient.pages.read(first["excerpt"]["content"]["cursor"])
    initial = recipient.pages.read(first["previous_page"])
    for piece in (body, attachment, initial):
        assert piece["attachment_reference"] == snapshots[0]["reference"]
        assert piece["resource"] == files[0].id and piece["revision"] == 1
    assert body["source_field"] == "message" and "previous_page" not in body
    assert attachment["previous_page"] == first["previous_page"]
    assert body["content"] + first["message"] == note
    assert (
        initial["content"] + attachment["content"] + first["content"] == original + "0"
    )
    assert company.mail["reader"] == snapshots


def test_delegate_projects_the_actual_provider_history_but_keeps_original_events(
    company, monkeypatch
):
    from illustrated_agents import Response
    from morpheus.enterprise import tools as module
    from morpheus.enterprise.run import request

    files = [document(company, str(i) * PAGE_SIZE) for i in range(4)]
    session = Session(
        company,
        Slot("owner", 1, "Monday", 0, "10:00", "Compare the notes.", 0),
        Buffer(0),
        "D0T0",
    )

    def call(identifier, name, **args):
        return dict(
            id=identifier,
            type="function",
            function=dict(name=name, arguments=encode(args)),
        )

    class Reader:
        def generate(self, messages, tools=None):
            results = [
                json.loads(m["content"]) for m in messages if m["role"] == "tool"
            ]
            if not results:
                batch = [call(a.id, "read_resource", resource=a.id) for a in files]
                return Response(tool_call=batch[0], metadata={"remaining": batch[1:]})
            assert sum(len(r["content"]) for r in results) <= HISTORY_CHARS
            if len(results) == len(files):
                assert "read_document_page" in {s["function"]["name"] for s in tools}
                cursor = results[0]["excerpt"]["content"]["cursor"]
                return Response(
                    tool_call=call("recover", "read_document_page", cursor=cursor)
                )
            assert len(results) == len(files) + 1
            assert results[-1]["content"] + results[0]["content"] == files[0].content
            return Response(content="The first record was checked.")

    monkeypatch.setattr(module, "DeepSeekModel", lambda model, *, max_tokens: Reader())
    module.delegate(session, Workspace(company), request(session), None, False)
    assert session.execution["calls"] == len(files) + 1
    results = [e["data"] for e in session.events if e["action"] == "result"]
    assert [r["content"] for r in results[:-1]] == [a.content for a in files]
    assert all("excerpt" not in r for r in results)
    assert session.events[-1]["data"]["text"] == "The first record was checked."
