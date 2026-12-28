"""Exercise the native tool registry against current permissions and pinned definitions."""

from illustrated_agents import Response
import pytest

from helpers import company_db
from morpheus.simulation.actions import build_tools
from morpheus.simulation.releases import begin, publish
from morpheus.simulation.snapshot import employee_view


@pytest.fixture
def delegation():
    with company_db() as db:
        pin = begin(db, "beng-6", "release", "read")
        pin["components"]["Tool"]["definition"]["connected"] = ["Files"]
        yield db, pin, []


def run(tools, action, **kwargs):
    return tools.execute(Response(content="", tool_call={"tool": action, "kwargs": kwargs}))


def test_retrieval_and_files_recheck_current_grants(delegation):
    db, pin, records = delegation
    uid = pin["employee"]
    readable = employee_view(db, uid)["readable"]
    ref = next(iter(readable))
    foreign = next(iter(set(employee_view(db, "incmd-1")["readable"]) - set(readable)))
    tools = build_tools(db, pin, records)
    hits = run(tools, "search_materials", query=ref)["hits"]
    assert [hit["ref"] for hit in hits] == [ref]
    assert records[-1]["args"] == {"query": ref} and records[-1]["component"] == "RAG"
    material = run(tools, "read_file", ref=ref)
    assert hits[0]["content"] == material["content"]
    assert "error" in run(tools, "read_file", ref=foreign)
    assert "error" in run(tools, "search_materials", query=foreign)
    db.execute("DELETE FROM reader WHERE employee=? AND ref=?", (uid, ref))
    assert "error" in run(tools, "search_materials", query=ref)
    assert "error" in run(tools, "read_file", ref=ref)
    assert not any(row["ok"] for row in records[-4:])
    assert material["content"] not in str(records[-1]["result"])


def test_file_access_does_not_imply_membership_in_the_index(delegation):
    db, pin, records = delegation
    ref = next(iter(employee_view(db, pin["employee"])["readable"]))
    pin["components"]["RAG"]["definition"]["sources"] = []
    tools = build_tools(db, pin, records)
    assert "error" in run(tools, "search_materials", query=ref)
    assert run(tools, "read_file", ref=ref)["ref"] == ref


def test_skill_and_memory_are_bound_to_the_delegation(delegation):
    db, pin, records = delegation
    first = build_tools(db, pin, records)
    pin["components"]["Skill"]["definition"]["checks"].append("changed after registration")
    assert "changed after registration" not in run(first, "load_skill")["checks"]
    assert records[-1]["component"] == "Skill"
    entry = "核验交付证据时请标注修订号"
    version = publish(db, "pleng-3", "Memory", pin["release"], {"entries": [entry]}, at="D1")
    new = begin(db, pin["employee"], pin["work_id"], "second")
    second = build_tools(db, new, records)
    assert "error" in run(first, "retrieve_memory", query=entry)
    assert records[-1]["release"] == pin["release"]
    assert run(second, "retrieve_memory", query="修订号")["entries"] == [entry]
    assert records[-1]["release"] == version and records[-1]["revision"] == 2
    assert records[-1]["delegation_id"] == "second"


def test_service_catalog_cannot_grant_credentials_or_change_the_actor(delegation):
    db, pin, records = delegation
    services = pin["components"]["Tool"]["definition"]
    services.update(connected=[], declared=["Files"], descriptions={"Files": "读取本人获准文件。"})
    denied = build_tools(db, pin, records)
    schemas = {s["function"]["name"]: s["function"] for s in denied.schemas}
    assert "send_mail" not in schemas
    assert schemas["read_file"]["description"] == services["descriptions"]["Files"]
    ref = next(iter(employee_view(db, pin["employee"])["readable"]))
    assert "error" in run(denied, "read_file", ref=ref)
    services["connected"] = ["Files"]
    allowed = build_tools(db, pin, records)
    assert "error" in run(allowed, "read_file", ref=ref, employee="incmd-1")
    assert "error" in run(allowed, "read_file", ref=" ")
    assert run(allowed, "read_file", ref=ref)["ref"] == ref
    assert all(r["employee"] == pin["employee"] for r in records)


def test_explicit_unavailable_revision_never_falls_back_to_another(delegation):
    db, pin, records = delegation
    ref = next(iter(employee_view(db, pin["employee"])["readable"]))
    unavailable = ref.split("@")[0] + "@99"
    tools = build_tools(db, pin, records)
    assert "error" in run(tools, "read_file", ref=unavailable)
    assert "error" in run(tools, "search_materials", query=unavailable)
