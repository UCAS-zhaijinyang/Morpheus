"""Only an explicit, authorized review can promote a project lesson into Memory."""

import pytest

from helpers import ToolTurns, company_db
from morpheus.simulation import experience, releases
from morpheus.simulation.assistant import delegate
from morpheus.simulation.maintenance import Maintenance
from morpheus.simulation.snapshot import fingerprint
from morpheus.simulation.storage import set_clock


@pytest.fixture
def db():
    with company_db() as db:
        experience.install(db)
        set_clock(db, 1, 540)
        yield db


def tools(db, uid, team, source):
    releases.begin(db, uid, team, source)
    return experience.Experience(db, source).tools(uid)


def memory(pin):
    return pin["components"]["Memory"]["definition"]


def test_approved_note_retains_author_publisher_source_and_scope_across_days(db):
    old = releases.begin(db, "beng-6", "release", "first")
    [propose] = tools(db, "beng-6", "release", "first")
    lesson = "账期调整时，应保留历史账单的结算参考值。"
    result = propose(lesson)
    assert result == dict(
        proposal="1",
        revision=1,
        name="Memory",
        team="release",
        author="beng-6",
        source="first",
        status="pending",
        review_available=True,
    )
    assert "error" in propose(lesson)
    assert memory(old) == memory(releases.release(db))
    assert experience.pending(db, "pleng-3") == {"release": 1}
    assert not experience.pending(db, "engmgr-1")
    set_clock(db, 2, 540)
    _, queue, review = tools(db, "pleng-3", "release", "review")
    pending = queue()
    assert pending["proposals"] == [
        dict(proposal="1", author="beng-6", source="first", note=lesson, day=1, minute=540)
    ]
    reply = review("1", "publish", pending["base"])
    assert reply["status"] == "published" and reply["release"] == "release-2"
    assert reply["publisher"] == "pleng-3" and reply["author"] == "beng-6"
    assert not queue()["proposals"] and not experience.pending(db, "pleng-3")
    assert "error" in review("1", "publish", "release-2")
    assert releases.begin(db, "beng-6", "release", "first") == old
    assert memory(releases.begin(db, "pleng-3", "release", "review")) == memory(old)
    current = memory(releases.begin(db, "engmgr-1", "release", "new"))
    initial = memory(old)
    assert current["entries"] == initial["entries"]
    assert current["projects"] == {
        **initial["projects"],
        "release": [*initial["projects"]["release"], lesson],
    }
    assert lesson not in str(releases.visible_memory(db, "incmd-1", current))
    provenance = releases.provenance(db, "Memory")
    assert provenance["publisher"] == "pleng-3" and provenance["author"] == "beng-6"
    assert db.execute(
        "SELECT source,reviewed_by,review_day,published_in FROM memory_proposal"
    ).fetchone() == ("first", "review", 2, "release-2")
    releases.rollback(db, "pleng-3", "Memory", "release-2", "release-1", at="D2")
    assert memory(releases.release(db)) == initial
    assert memory(releases.release(db, "release-2")) == current


def test_missing_reviewer_stays_pending_and_cross_project_review_is_denied(db):
    [propose] = tools(db, "supops-1", "continuity", "a")
    note = propose("监测时间与反馈时间应分别记录")
    assert not note["review_available"]
    _, queue, review = tools(db, "pleng-3", "brief", "b")
    assert queue()["proposals"] == []
    assert "error" in review(note["proposal"], "publish", "release-1")
    assert experience.pending(db, "pleng-3") == {}
    db.execute("INSERT INTO group_member(uid,team) VALUES ('pleng-3','continuity')")
    assert experience.pending(db, "pleng-3") == {"continuity": 1}
    assert not queue()["proposals"]  # This delegation is still bound to brief.
    _, queue, review = tools(db, "pleng-3", "continuity", "c")
    assert len(queue()["proposals"]) == 1
    assert "error" in review("1", "accept", "release-1")
    assert "error" in review("1", "reject", "release-0")
    declined = review("1", "reject", "release-1")
    assert declined["status"] == "rejected" and declined["release"] is None
    assert not queue()["proposals"] and releases.release(db)["release"] == "release-1"


def test_live_grants_and_private_identifier_checked_at_use(db):
    [propose] = tools(db, "beng-6", "release", "a")
    _, queue, review = tools(db, "pleng-3", "release", "b")
    assert "error" in propose("客户账号 ACCT-000012345678-9999")
    assert not queue()["proposals"]
    proposal = propose("历史账期应回查")["proposal"]
    with pytest.raises(PermissionError):
        experience.Experience(db, "a").tools("engmgr-1")[0]("借用其他人的委托")
    db.execute("DELETE FROM group_member WHERE uid='beng-6' AND team='release'")
    with pytest.raises(PermissionError):
        propose("成员已退出")
    db.execute("DELETE FROM publisher WHERE employee='pleng-3' AND name='Memory'")
    with pytest.raises(PermissionError):
        queue()
    with pytest.raises(PermissionError):
        review(proposal, "publish", "release-1")
    db.execute("INSERT INTO publisher VALUES ('pleng-3','Memory')")
    db.execute("DELETE FROM group_member WHERE uid='pleng-3' AND team='release'")
    with pytest.raises(PermissionError):
        review(proposal, "publish", "release-1")
    assert not experience.pending(db, "pleng-3")


def test_stale_publication_keeps_pending_and_transaction_rollback_preserves_both(db):
    [propose] = tools(db, "beng-6", "release", "a")
    propose("发布后应校对原始报表")
    _, queue, review = tools(db, "pleng-3", "release", "b")
    base = queue()["base"]
    head = releases.publish(db, "engmgr-1", "Prompt", base, {"template": "核实项目状态"}, at="D1")
    before = fingerprint(db)
    assert "error" in review("1", "publish", base)
    assert fingerprint(db) == before
    db.execute("BEGIN")
    assert review("1", "publish", head)["release"] == "release-3"
    db.rollback()
    assert fingerprint(db) == before and len(queue()["proposals"]) == 1


def test_native_delegations_share_service_but_only_publisher_can_review(db):
    def job(uid, source, *calls):
        return delegate(
            db,
            uid,
            "处理项目经验",
            source,
            ToolTurns(calls),
            work_id="release",
            extensions=(Maintenance(db), experience.Experience(db, source)),
        )

    lesson = "月末切换后校验旧账单"
    first = job("beng-6", "one", ("propose_memory", {"note": lesson}))
    assert first["records"][0]["result"]["source"] == "one"
    result = job(
        "pleng-3",
        "two",
        ("list_memory_proposals", {}),
        ("review_memory", dict(proposal="1", decision="publish", base="release-1")),
        ("retrieve_memory", dict(query="release")),
    )
    assert result["release"] == "release-1"
    assert result["records"][1]["result"]["release"] == "release-2"
    assert lesson not in result["records"][2]["result"]["entries"]
    later = job("engmgr-1", "three", ("retrieve_memory", dict(query="release")))
    assert lesson in later["records"][0]["result"]["entries"]
