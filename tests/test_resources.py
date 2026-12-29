"""Native resource entry points must route by versioned ID without guessing file names."""

from illustrated_agents import Response

from helpers import company_db
from morpheus.simulation.actions import build_tools
from morpheus.simulation.collaboration import Collaboration
from morpheus.simulation.releases import begin
from morpheus.simulation.resources import catalog, doc_ref, file_ref, identity
from morpheus.simulation.snapshot import employee_view
from morpheus.simulation.workspace import Workspace


def bind(db, uid, name, *extensions, enabled=None, work_products=None):
    pin = begin(db, uid, "continuity", name)
    service = pin["components"]["Tool"]["definition"]
    service["connected"] = (
        enabled if enabled is not None else ["Files", *(s.name for s in extensions)]
    )
    if work_products is not None:
        sources = pin["components"]["RAG"]["definition"]["sources"]
        sources[:] = [key for key in sources if key != "work_products"]
        if work_products:
            sources.append("work_products")
    records = []
    tools = build_tools(db, pin, records, extensions=extensions)

    def call(action, **kwargs):
        assert action in tools.registry
        return tools.execute(Response(content="", tool_call={"tool": action, "kwargs": kwargs}))

    call.schemas = {row["function"]["name"]: row["function"] for row in tools.schemas}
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


def test_work_product_body_search_is_opt_in_and_lists_only_authorized_current_versions(tmp_path):
    from morpheus.world import provenance

    with company_db() as db:
        provenance.install(db)
        workspace, collab = Workspace(db, tmp_path), Collaboration(db)
        owner, peer = "supops-1", "incmd-1"
        write, _, _, _ = bind(db, owner, "writer", workspace, collab)
        legacy, _, _, _ = bind(db, peer, "legacy", workspace, collab, work_products=False)
        ask, records, _, _ = bind(db, peer, "reader", workspace, collab, work_products=True)
        old_prompt = (
            "Search authorized initial materials and file or document names. Only hits "
            "contain original content. Use read on a result ref for other resources."
        )
        assert legacy.schemas["search"]["description"] == old_prompt
        assert "contents" in ask.schemas["search"]["description"]
        body = "协同关键词 Aquamarine637 独立核对"
        filename, title = "a.md", "b"
        file = write("write", ref=file_ref("project/continuity", filename, 0), text=body)["ref"]
        doc = write("write", ref=doc_ref("continuity", title, 0), text=body)["ref"]
        private = write("write", ref=file_ref("personal/" + owner, "hidden.md", 0), text=body)[
            "ref"
        ]
        assert "error" in legacy("search", query="aquamarine637")
        assert legacy("search", query=doc)["resources"] == {doc: title}
        # A content search does not invoke Matrix read or present a work product body to the model.
        collab.matrix = object()
        listing = ask("search", query="aquamarine637")
        assert listing == {"hits": [], "resources": {file: filename, doc: title}}
        assert len(records) == 1 and records[0]["tool"] == "search_materials"
        provenance.contacts(db, records, 0)
        assert not db.execute("SELECT 1 FROM channel_contact").fetchone()
        collab.matrix = None
        assert ask("read", ref=doc)["body"] == ask("read", ref=file)["text"] == body
        provenance.contacts(db, records, 1)
        assert {c for (c,) in db.execute("SELECT citation FROM channel_contact")} == {file, doc}
        assert write("share", ref=private, recipient=peer)["access"] == "read"
        assert private in ask("search", query="aquamarine637")["resources"]
        db.execute("DELETE FROM workspace_share WHERE recipient=?", (peer,))
        updated_file = write("write", ref=file, text="Caramel718 已校准")["ref"]
        updated_doc = write("write", ref=doc, text="Caramel718 已校准")["ref"]
        assert "error" in ask("search", query="aquamarine637")
        assert ask("search", query="已校准 Caramel718")["resources"] == {
            updated_file: filename,
            updated_doc: title,
        }
        assert "error" in ask("search", query=file)
        assert ask("read", ref=file)["text"] == body
        db.execute("DELETE FROM group_member WHERE uid=? AND team='continuity'", (peer,))
        assert "error" in ask("search", query="Caramel718")
        assert "error" in ask("read", ref=updated_doc)


def test_body_matching_respects_mounted_services_and_detects_modified_blobs(tmp_path):
    with company_db() as db:
        workspace, collab = Workspace(db, tmp_path), Collaboration(db)
        write, _, _, _ = bind(db, "supops-1", "writes", workspace, collab)
        text = "Pinecone781 安排"
        result = write("write", ref=file_ref("project/continuity", "data.md", 0), text=text)
        doc = write("write", ref=doc_ref("continuity", "other", 0), text=text)["ref"]
        files, _, _, _ = bind(
            db, "incmd-1", "files", workspace, collab, enabled=["Workspace"], work_products=True
        )
        docs, _, _, _ = bind(
            db, "incmd-1", "docs", workspace, collab, enabled=["Collaboration"], work_products=True
        )
        assert files("search", query="Pinecone781")["resources"] == {result["ref"]: "data.md"}
        assert docs("search", query="Pinecone781")["resources"] == {doc: "other"}
        (tmp_path / result["sha"]).write_text("unverified936", encoding="utf-8")
        assert "error" in files("search", query="unverified936")
        assert "error" in files("search", query="Pinecone781")
