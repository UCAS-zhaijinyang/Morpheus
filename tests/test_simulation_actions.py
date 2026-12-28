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


@pytest.mark.parametrize("value", ["", "load", "none"])
def test_only_a_no_argument_tool_can_normalize_a_single_placeholder(delegation, value):
    db, pin, records = delegation
    tools = build_tools(db, pin, records)
    expected = run(tools, "load_skill")
    assert run(tools, "load_skill", _placeholder=value) == expected
    assert records[-1]["normalized_placeholder"] and records[-1]["args"] == {}
    ref = next(iter(employee_view(db, pin["employee"])["readable"]))
    for name, args in (
        ("read_file", dict(ref=ref, _placeholder=value)),
        ("load_skill", dict(_placeholder=value, employee="incmd-1")),
        ("load_skill", dict(_placeholder={"unexpected": 1})),
        ("load_skill", dict(unknown=value)),
    ):
        assert run(tools, name, **args) == {"error": "Invalid tool arguments"}
        assert "normalized_placeholder" not in records[-1]


def test_shared_memory_is_versioned_scoped_and_distinct_from_sources(delegation):
    db, pin, records = delegation
    uid = pin["employee"]
    before = build_tools(db, pin, records)

    def recall(query):
        return run(before, "retrieve_memory", query=query)

    old = recall("RELEASE")
    assert old["entries"] and set(old["scopes"]) == {"release"}
    assert recall("release 结算周期")["entries"] == [old["entries"][0]]
    assert recall("生产环境")["scopes"] == [None]
    assert "error" in recall("continuity") and "error" in recall("时间戳")
    assert "error" in recall("R000000001") and "error" in recall("结算周期 不存在")
    release = publish(
        db,
        "pleng-3",
        "Memory",
        pin["release"],
        {"entries": [], "projects": {"release": ["新的项目经验"]}},
        at="D2",
    )
    assert recall("release") == old
    after = build_tools(db, begin(db, uid, "release", "after"), records)
    assert run(after, "retrieve_memory", query="release")["entries"] == ["新的项目经验"]
    assert records[-1]["release"] == release
    db.execute("DELETE FROM group_member WHERE uid=? AND team='release'", (uid,))
    assert "error" in recall("release")
    assert "error" in run(after, "retrieve_memory", query="新的项目经验")


def test_memory_maintenance_cannot_read_replace_or_clear_out_of_scope_notes(delegation):
    from morpheus.simulation.maintenance import Maintenance
    from morpheus.simulation.releases import release, rollback
    from morpheus.simulation.storage import encode

    db, _, _ = delegation
    inspect, update = Maintenance(db).tools("pleng-3")
    current = inspect("Memory")
    assert set(current["definition"]["projects"]) == {"brief", "release"}
    original = release(db)["components"]["Memory"]["definition"]
    assert "continuity" in original["projects"]
    blocked = {"entries": [], "projects": {"continuity": []}}
    assert "error" in update("Memory", current["base"], encode(blocked))
    assert release(db)["release"] == current["base"]
    allowed = {"entries": ["新口径"], "projects": {"brief": []}}
    new = update("Memory", current["base"], encode(allowed))
    saved = release(db)["components"]["Memory"]["definition"]
    assert saved["projects"] == dict(original["projects"], brief=[])
    assert saved["entries"] == ["新口径"]
    rollback(db, "pleng-3", "Memory", new["release"], current["base"], at="D3")
    assert release(db)["components"]["Memory"]["definition"] == original
