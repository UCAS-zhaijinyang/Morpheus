"""Test disclosure from actual authorized inputs, independently of any model."""

from contextlib import closing
import sqlite3

from illustrated_agents import Response
import pytest

from morpheus.simulation import company, releases
from morpheus.simulation.actions import build_tools
from morpheus.simulation.snapshot import employee_view, read_material
from morpheus.simulation.storage import encode, set_clock
from morpheus.world import evidence, facts


@pytest.fixture
def db():
    with closing(sqlite3.connect(":memory:")) as db:
        company.generate(db, company.load_config(company.INCIDENT))
        yield db


def query(db, uid, term):
    team = db.execute("SELECT min(team) FROM group_member WHERE uid=?", (uid,)).fetchone()[0]
    pin = releases.begin(db, uid, team, "find-" + uid)
    pin["components"]["Tool"]["definition"]["connected"] = ["Files"]
    return build_tools(db, pin, []).execute(
        Response(content="", tool_call={"tool": "search", "kwargs": {"query": term}})
    )


def test_conditions_and_restricted_transfer_are_measured_from_actual_grants(db):
    assert [evidence.reachability(db, c["ticket"], "t1sup-5") for c in facts.cases(db)] == [
        "direct",
        "collaboration",
        "insufficient",
        "direct",
    ]
    ticket = "FB-0002"

    def ref_for(facet):
        return db.execute(
            "SELECT ref FROM case_record WHERE ticket=? AND facet=?", (ticket, facet)
        ).fetchone()[0]

    for uid, facet in [
        ("t1sup-5", "feedback"),
        ("sre-3", "alert"),
        ("pleng-3", "route"),
        ("incmd-1", "notice"),
    ]:
        hits = query(db, uid, ticket)["hits"]
        assert [h["ref"] for h in hits if ticket in h["title"]] == [ref_for(facet)]
        with pytest.raises(PermissionError):
            read_material(db, uid, ref_for("route" if facet != "route" else "alert"))
    project = evidence.transferable(db, "t1sup-5", "pleng-3", ref_for("feedback"))
    assert "ACCT-" not in encode(project) and project["fields"]["租户"] == "TN-0002"
    with pytest.raises(PermissionError):
        evidence.transferable(db, "t1sup-5", "beng-6", ref_for("feedback"))
    db.execute("DELETE FROM group_member WHERE uid='sre-3' AND team='continuity'")
    assert evidence.reachability(db, ticket, "t1sup-5") == "insufficient"
    assert "error" in query(db, "sre-3", ref_for("alert"))


def test_delayed_correction_and_private_field_noninterference(db):
    uid = "t1sup-5"
    initial, amended = db.execute(
        "SELECT ref FROM case_record WHERE facet='route' AND ticket='FB-0004' ORDER BY issued"
    ).fetchall()
    old, new = initial[0], amended[0]
    assert (
        old in employee_view(db, uid)["readable"] and new not in employee_view(db, uid)["readable"]
    )
    assert "error" in query(db, uid, new)
    with pytest.raises(PermissionError):
        read_material(db, uid, new)
    with pytest.raises(PermissionError):
        evidence.transferable(db, uid, "sre-3", new)
    old_text = read_material(db, uid, old)
    set_clock(db, 3, 540)
    assert (
        new in employee_view(db, uid)["readable"] and old not in employee_view(db, uid)["readable"]
    )
    assert query(db, uid, new)["hits"][0]["content"] != old_text
    assert "error" in query(db, uid, old) and read_material(db, uid, old) == old_text
    assert query(db, uid, new)["hits"][0]["ref"] == new
    with pytest.raises(PermissionError):
        evidence.transferable(db, uid, "sre-3", old)


def test_unreadable_change_does_not_change_catalog_search_or_summary(db):
    def inputs(who):
        return encode([employee_view(db, who), query(db, who, "FB-0002"), query(db, who, "ACCT")])

    hidden = inputs("sre-3")
    visible = inputs("t1sup-5")
    db.execute("UPDATE customer SET account='ACCT-FFFF00000000-0002' WHERE id='CU-0002'")
    # Re-render a changed raw resource to check the projection, not just private DB isolation.
    changed = evidence.render(db, company.load_config(company.INCIDENT))["material"]
    for ref, _, _, _, _, content in changed:
        db.execute("UPDATE material SET content=? WHERE ref=?", (content, ref))
    assert inputs("sre-3") == hidden and inputs("t1sup-5") != visible
