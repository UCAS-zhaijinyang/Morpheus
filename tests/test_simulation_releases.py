"""Branch-scoped release history and per-delegation version pinning."""

from contextlib import closing
import sqlite3

import pytest

from helpers import company_db
from morpheus.simulation.releases import begin, install, provenance, publish, release, rollback
from morpheus.simulation.snapshot import employee_view, fingerprint


SKILL = {"name": "版本复核", "checks": ["交付时注明证据的版本和来源"]}


@pytest.fixture
def db():
    with company_db() as branch:
        yield branch


def test_all_new_delegations_share_the_release_while_existing_one_stays_pinned(db):
    old = begin(db, "incmd-1", "continuity", "open")
    current = publish(db, "engmgr-1", "Skill", "release-1", SKILL, author="supops-1", at="D1T10")
    assert current == "release-2"
    install(db)  # resuming must not reset the head
    assert old == begin(db, "incmd-1", "continuity", "open")
    assert old["components"] == release(db, "release-1")["components"]
    members = list(db.execute("SELECT uid,min(team) FROM group_member GROUP BY uid"))
    assert len(members) == 8
    for user, team in members:
        delegation = begin(db, user, team, f"new-{user}")
        assert delegation["release"] == current
        assert delegation["components"] == {
            **old["components"],
            "Skill": {"revision": 2, "definition": SKILL},
        }
        view = employee_view(db, user)["harness"]
        assert view["release"] == current
        assert view["components"] == {k: v["revision"] for k, v in delegation["components"].items()}
    assert provenance(db, "Skill") == dict(
        name="Skill",
        revision=2,
        published_in=current,
        parent="release-1",
        author="supops-1",
        publisher="engmgr-1",
        at="D1T10",
        restored_from=None,
    )
    assert provenance(db, "Prompt")["published_in"] == "release-1"
    assert db.execute("SELECT count(*) FROM harness_revision").fetchone() == (6,)


def test_delegation_identity_and_work_are_not_interchangeable(db):
    with pytest.raises(PermissionError):
        begin(db, "outsider", "continuity", "unknown")
    with pytest.raises(PermissionError):
        begin(db, "beng-6", "brief", "outside-team")
    begin(db, "supops-1", "continuity", "A")
    with pytest.raises(ValueError, match="bound"):
        begin(db, "incmd-1", "continuity", "A")
    with pytest.raises(ValueError, match="bound"):
        begin(db, "supops-1", "brief", "A")
    db.execute("DELETE FROM group_member WHERE uid='supops-1' AND team='continuity'")
    with pytest.raises(PermissionError):
        begin(db, "supops-1", "continuity", "A")


def test_compare_and_swap_acl_and_restore(db):
    first = release(db)
    second = publish(db, "engmgr-1", "Skill", "release-1", SKILL, at="D1")
    before = fingerprint(db)
    for actor in ("supops-1", "pleng-3"):
        with pytest.raises(PermissionError):
            publish(db, actor, "Skill", second, SKILL, at="D2")
    with pytest.raises(ValueError, match="stale"):
        publish(db, "engmgr-1", "Prompt", "release-1", {"template": "review"}, at="D2")
    with pytest.raises(ValueError, match="author"):
        publish(db, "engmgr-1", "Skill", second, SKILL, author="unknown", at="D2")
    assert fingerprint(db) == before
    assert rollback(db, "engmgr-1", "Skill", second, "release-1", at="D3") == "release-3"
    assert provenance(db, "Skill")["restored_from"] == "release-1"
    assert release(db)["components"]["Skill"] == {**first["components"]["Skill"], "revision": 3}
    assert release(db, second)["components"]["Skill"]["definition"] == SKILL
    assert first == release(db, "release-1")


@pytest.mark.parametrize(
    "owner,name,bad",
    [
        ("engmgr-1", "Prompt", {"template": " "}),
        ("engmgr-1", "Skill", {"template": "wrong type"}),
        ("pleng-3", "Memory", {"entries": [{"private": "personal"}]}),
        ("pleng-3", "RAG", {"retriever": "BM25", "sources": ["unregistered"]}),
        ("pleng-3", "Tool", {"declared": ["new"], "connected": []}),
        ("pleng-3", "Tool", {"declared": ["Files"], "connected": ["unavailable"]}),
        ("pleng-3", "Tool", {"declared": ["Files"], "connected": [], "credential": "private"}),
    ],
)
def test_invalid_publication_preserves_branch(db, owner, name, bad):
    before = fingerprint(db)
    with pytest.raises(ValueError, match="definition"):
        publish(db, owner, name, "release-1", bad, at="D1")
    assert fingerprint(db) == before


def test_validated_live_bindings_and_separate_branch_copies(db):
    with closing(sqlite3.connect(":memory:")) as branch:
        db.backup(branch)
        tools = release(branch)["components"]["Tool"]["definition"]
        new = {**tools, "descriptions": {"Files": "读取获准文件"}}
        publish(branch, "pleng-3", "Tool", "release-1", new, at="D1")
        assert release(branch)["components"]["Tool"]["definition"] == new
        assert release(db)["release"] == "release-1"
        assert release(db)["components"]["Tool"]["definition"] == tools
        db.execute("BEGIN")
        publish(db, "pleng-3", "Memory", "release-1", {"entries": ["待核对服务范围"]}, at="D1")
        assert release(db)["release"] == "release-2"
        db.rollback()
        assert release(db)["release"] == "release-1"


def test_stale_writer_and_uncommitted_changes_on_another_connection(db, tmp_path):
    path = tmp_path / "branch.sqlite3"
    with closing(sqlite3.connect(path)) as writer, closing(sqlite3.connect(path)) as reader:
        db.backup(writer)
        stale = release(reader)["release"]
        writer.execute("BEGIN")
        publish(writer, "engmgr-1", "Skill", stale, SKILL, at="D1")
        assert release(reader)["release"] == stale
        writer.commit()
        with pytest.raises(ValueError, match="stale"):
            publish(reader, "pleng-3", "Memory", stale, {"entries": ["待核对范围"]}, at="D1")
        assert release(reader)["components"]["Skill"]["definition"] == SKILL
