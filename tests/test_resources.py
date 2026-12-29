"""Native resource entry points must route by versioned ID without guessing file names."""

from illustrated_agents import Response

from helpers import company_db
from morpheus.simulation.actions import build_tools
from morpheus.simulation.collaboration import Collaboration
from morpheus.simulation.releases import begin
from morpheus.simulation.resources import catalog, doc_ref, file_ref, identity
from morpheus.simulation.snapshot import employee_view
from morpheus.simulation.workspace import Workspace


def bind(db, uid, name, *extensions, enabled=None):
    pin = begin(db, uid, "continuity", name)
    service = pin["components"]["Tool"]["definition"]
    service["connected"] = (
        enabled if enabled is not None else ["Files", *(s.name for s in extensions)]
    )
    records = []
    tools = build_tools(db, pin, records, extensions=extensions)

    def call(action, **kwargs):
        assert action in tools.registry
        return tools.execute(Response(content="", tool_call={"tool": action, "kwargs": kwargs}))

    return call, records, set(tools.registry), service


def test_same_title_distinct_versions_and_metadata_are_not_body_reads(tmp_path):
    with company_db() as db:
        workspace, collab = Workspace(db, tmp_path), Collaboration(db)
        actor = "supops-1"
        run, records, tools, _ = bind(db, actor, "current", workspace, collab)
        assert {"read", "write", "search", "share"} <= tools
        assert (
            not {
                "read_file",
                "search_materials",
                "read_workspace",
                "write_workspace",
                "share_workspace",
                "read_document",
                "edit_document",
            }
            & tools
        )
        scope, name = "project/continuity", "工单摘要.md"
        file = run("write", ref=file_ref(scope, name, 0), text="私有工作内容")["ref"]
        doc = run("write", ref=doc_ref("continuity", name, 0), text="协作文本")["ref"]
        assert file != doc
        assert run("search", query=name)["resources"] == {file: name, doc: name}
        assert not any(term in str(records[-1]["result"]) for term in ("私有工作内容", "协作文本"))
        assert records[-1]["interface"] == "search" and records[-1]["component"] == "RAG"
        assert records[-1]["tool"] == "search_materials"
        assert employee_view(db, actor)["readable"].items() >= {file: name, doc: name}.items()
        assert "error" in run("read", ref=name)
        assert "error" in run("read", ref=file_ref(scope, name, 5))
        assert run("read", ref=file)["text"] == "私有工作内容"
        assert records[-1]["tool"] == "read_workspace" and records[-1]["kind"] == "Workspace"
        assert run("read", ref=doc)["body"] == "协作文本"
        assert records[-1]["tool"] == "read_document" and records[-1]["kind"] == "Collaboration"
        assert "error" in run("write", ref=file_ref(scope, name, "latest"), text="blind")
        later = run("write", ref=file, text="修订")["ref"]
        assert run("read", ref=file_ref(scope, name, "latest"))["citation"] == later
        assert run("read", ref=file)["text"] == "私有工作内容"
        assert "error" in run("write", ref=file, text="stale")
        assert "error" in run("search", query=file)
        assert run("search", query=later)["resources"] == {later: name}
        db.execute("DELETE FROM group_member WHERE uid=? AND team='continuity'", (actor,))
        assert not {file, later, doc} & catalog(db, actor).keys()
        for ref in (file, later, doc):
            assert "error" in run("read", ref=ref)
            assert "error" in run("search", query=ref)


def test_service_removal_and_personal_share_do_not_fall_back_to_a_different_source(tmp_path):
    with company_db() as db:
        workspace, collab = Workspace(db, tmp_path), Collaboration(db)
        owner, peer = "supops-1", "incmd-1"
        run, _, _, _ = bind(db, owner, "a", workspace, collab)
        name = "清单.md"
        own = file_ref("personal/" + owner, name, 0)
        personal = run("write", ref=own, text="文件")["ref"]
        doc = run("write", ref=doc_ref("continuity", name, 0), text="项目正文")["ref"]
        assert "error" in run("write", ref=doc, text="ACCT-000000000000-0001")
        assert "error" in run("share", ref=doc, recipient=peer)
        assert "error" in run("share", ref=file_ref("personal/" + owner, name, 2), recipient=peer)
        assert personal not in catalog(db, peer)
        original = next(ref for ref in catalog(db, owner) if ref.startswith("R"))
        restricted, denied, tools, svc = bind(
            db, owner, "b", workspace, collab, enabled=["Collaboration"]
        )
        assert "share" not in tools
        assert catalog(db, owner, svc) == {doc: name}
        assert employee_view(db, owner, services=svc)["readable"] == {doc: name}
        for unavailable in (personal, original):
            assert "error" in restricted("read", ref=unavailable)
            assert "error" in restricted("search", query=unavailable)
        assert "error" in restricted("write", ref=personal, text="变化")
        assert not any(row["ok"] for row in denied)
        assert restricted("search", query=name) == {"hits": [], "resources": {doc: name}}
        assert restricted("read", ref=doc)["body"] == "项目正文"
        receipt = run("share", ref=personal, recipient=peer)
        assert receipt["access"] == "read" and receipt["ref"] == personal
        assert personal in catalog(db, peer)
        other, _, _, _ = bind(db, peer, "c", workspace, collab)
        assert other("read", ref=personal)["text"] == "文件"
        assert "error" in other("share", ref=personal, recipient=owner)
        assert "error" in other("write", ref=personal, text="变化")


def test_citations_round_trip_title_escaping():
    title = "表格:测试,@1%2C"
    token = doc_ref("continuity", title, 2)
    assert "," not in token
    assert identity(token) == (["document", "continuity", title], "2")
    assert identity(doc_ref("continuity", title, "latest")) is None
    assert identity(file_ref("personal/test", "notes", 0)) is None


def test_invalid_file_creation_explains_space_separator_without_guessing(tmp_path):
    with company_db() as db:
        workspace = Workspace(db, tmp_path)
        run, records, _, _ = bind(db, "supops-1", "draft", workspace)
        bad = "file:personal/supops-1/note.md@0"
        error = run("write", ref=bad, text="个人草稿")
        assert error["requested_ref"] == bad and "file:SPACE:FILENAME@0" in error["hint"]
        assert not records[-1]["ok"] and not db.execute("SELECT 1 FROM workspace_file").fetchone()
        fixed = "file:personal/supops-1:note.md@0"
        assert run("write", ref=fixed, text="个人草稿")["ref"] == fixed[:-1] + "1"
