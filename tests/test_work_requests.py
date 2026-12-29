"""A proposal, a receipt, delivery and acceptance are distinct project events."""

from itertools import count

import pytest
from helpers import ToolTurns, company_db

from morpheus.simulation import employees, requests, releases
from morpheus.simulation.assistant import delegate
from morpheus.simulation.collaboration import Collaboration
from morpheus.simulation.storage import encode, set_clock, state
from morpheus.simulation.workspace import Workspace
from morpheus.world import ledger, provenance

LEAD = "engmgr-1"
DEV = "beng-6"
PEER = "pleng-3"
MINUTES = "doc:release:例会纪要-D1@1"


@pytest.fixture
def project(tmp_path):
    with company_db() as db:
        collab = Collaboration(db)
        files = Workspace(db, tmp_path / "files")
        ledger.install(db)
        provenance.install(db)
        requests.install(db)
        db.execute("CREATE TABLE project_session(team,minutes_ref)")
        set_clock(db, 1, 540)
        serial = count()

        def work(uid, *calls):
            tag = f"job-{next(serial)}"
            service = requests.WorkRequests(db, "release", tag)
            result = delegate(
                db,
                uid,
                "跟进项目请求",
                tag,
                ToolTurns(calls),
                work_id="release",
                extensions=(collab, files, service),
                on_action=lambda job, _: ledger.record_latest(db, job, state(db)["day"], 1),
            )
            assert "error" not in result
            return result["records"]

        yield db, work


def create(**kwargs):
    return "create_work_request", dict({"assignee": DEV, "objective": "整理验收范围"}, **kwargs)


def update(base, action, **kwargs):
    return "update_work_request", dict(id="1", base=str(base), action=action, **kwargs)


def write(ref, text="交付内容"):
    return "write", dict(ref=ref, text=text)


@pytest.mark.parametrize("ref", ["file:project/release:checks.md@", "doc:release:客户验收@"])
def test_actual_submission_and_independent_review_are_required(project, ref):
    db, work = project
    work(LEAD, write(MINUTES[:-1] + "0"))
    db.execute("INSERT INTO project_session VALUES ('release',?)", (MINUTES,))
    [row] = work(LEAD, create(reference=MINUTES, due_day="3"))
    assert row["ok"] and employees.is_write(row)
    assert row["result"]["status"] == "requested"
    assert "整理验收范围" not in str(employees.operation_facts(dict(records=[row])))
    assert not requests.visible(db, "t1sup-5")
    assert requests.visible(db, DEV)["release"][0]["due_day"] == 3
    assert requests.summary(db)["pending_end"] == 1
    assert not work(LEAD, update(1, "accept"))[0]["ok"]
    assert not work(PEER, update(1, "decline"))[0]["ok"]
    assert not work(DEV, update(1, "submit", deliverable=MINUTES))[0]["ok"]
    set_clock(db, 2, 540)
    initial = work(
        DEV,
        write(ref + "0"),
        update(1, "accept"),
        update(1, "decline"),
        update(2, "submit", deliverable=ref + "1"),
    )
    assert [r["ok"] for r in initial] == [True, True, False, False]
    # An assignee editing the minutes cannot turn the meeting into an accepted work product.
    edited = work(DEV, write(MINUTES), update(2, "submit", deliverable=MINUTES[:-1] + "2"))
    assert [r["ok"] for r in edited] == [True, False]
    assert work(PEER, write(ref + "1"))[0]["ok"]
    assert not work(DEV, update(2, "submit", deliverable=ref + "2"))[0]["ok"]
    submitted = work(DEV, write(ref + "2"), update(2, "submit", deliverable=ref + "3"))
    assert all(r["ok"] for r in submitted)
    assert not work(DEV, update(3, "complete"))[0]["ok"]
    assert not work(LEAD, update(3, "complete"))[0]["ok"]
    review = work(
        LEAD,
        ("read", dict(ref=ref + "2")),
        update(3, "complete"),
        ("read", dict(ref=ref + "3")),
        update(3, "revise", note="补充历史范围"),
    )
    assert [r["ok"] for r in review] == [True, False, True, True]
    amended = work(
        DEV,
        update(4, "submit", deliverable=ref + "3"),
        write(ref + "3"),
        update(4, "submit", deliverable=ref + "4"),
    )
    assert [r["ok"] for r in amended] == [False, True, True]
    result = work(
        LEAD,
        update(5, "complete"),
        ("read", dict(ref=ref + "4")),
        update(5, "complete"),
        update(6, "revise"),
        create(),
    )
    assert [r["ok"] for r in result] == [False, True, True, False, False]
    assert result[2]["result"]["revision"] == 6
    assert result[2]["result"]["deliverable"] == ref + "4"
    requests.install(db)
    assert requests.summary(db) == dict(
        created=1,
        transitions=dict(requested=1, accepted=1, submitted=2, revision_requested=1, completed=1),
        unique_items=1,
        linked=1,
        cross_day=1,
        pending_end=0,
        completed=1,
    )
    suffix = requests.summary(db, after=1)
    assert suffix["created"] == suffix["linked"] == 0 and suffix["completed"] == 1
    assert requests.visible(db, DEV)["release"][0]["status"] == "completed"
    set_clock(db, 3, 540)
    assert not requests.visible(db, DEV)
    assert (
        work(DEV, ("list_work_requests", {}))[0]["result"]["requests"][0]["status"] == "completed"
    )
    assert db.execute("select count(*) from work_revision").fetchone() == (6,)
    assert db.execute(
        "select count(*) from service_source where relation='submitted'"
    ).fetchone() == (2,)


def test_request_grants_and_unlinked_decline(project):
    db, work = project
    rows = work(
        LEAD,
        create(assignee=LEAD),
        create(assignee="t1sup-5"),
        create(reference="file:personal/engmgr-1:secret@1"),
        create(reference="doc:brief:scope@1"),
        create(reference=MINUTES),
        create(reference="doc:release:notes@latest"),
        create(due_day="0"),
        create(objective="ACCT-123456789ABC-2026"),
        create(),
        create(objective=" 整理验收范围 "),
    )
    assert [r["ok"] for r in rows] == [False] * 8 + [True, False]
    assert work(DEV, update(1, "decline"))[0]["result"]["status"] == "declined"
    assert not work(DEV, update(2, "accept"))[0]["ok"]
    assert requests.summary(db)["linked"] == requests.summary(db)["pending_end"] == 0
    releases.begin(db, DEV, "release", "locked")
    service = requests.WorkRequests(db, "release", "locked")
    assert not service.tools(PEER)
    assert not requests.WorkRequests(db, "brief", "locked").tools(DEV)
    listing, issue, _ = service.tools(DEV)
    db.execute("DELETE FROM group_member WHERE uid=? AND team='release'", (DEV,))
    assert not service.tools(DEV) and not requests.visible(db, DEV)
    assert "error" in issue(PEER, "验收")
    with pytest.raises(PermissionError):
        listing()


@pytest.mark.parametrize(
    "ref",
    [
        "file:personal/engmgr-1:机密@1",
        "doc:brief:客户名单@3",
        "file:department/engineering:名单@1",
        "R999999999@1",
    ],
)
def test_request_free_text_cannot_share_private_titles(project, ref):
    db, work = project
    assert not work(LEAD, create(objective="核对" + ref))[0]["ok"]
    assert work(LEAD, create())[0]["ok"]
    assert not work(DEV, update(1, "accept", note=ref))[0]["ok"]
    assert requests.visible(db, PEER)["release"][0]["revision"] == 1


def test_shared_record_can_motivate_work_but_cannot_satisfy_it(project):
    db, work = project
    ref = db.execute(
        "SELECT ref FROM library_scope WHERE team='release' ORDER BY ref LIMIT 1"
    ).fetchone()[0]
    other = db.execute(
        "SELECT ref FROM library_scope WHERE team<>'release' ORDER BY ref LIMIT 1"
    ).fetchone()[0]
    assert not work(LEAD, create(reference=other))[0]["ok"]
    assert not work(LEAD, create(reference=ref.split("@")[0] + "@999"))[0]["ok"]
    db.execute("DELETE FROM reader WHERE ref=? AND employee=?", (ref, PEER))
    assert not work(LEAD, create(reference=ref))[0]["ok"]
    db.execute("INSERT INTO reader(employee,ref) VALUES(?,?)", (PEER, ref))
    assert work(LEAD, create(reference=ref))[0]["ok"]
    assert requests.visible(db, DEV)["release"][0]["reference"] == ref
    assert db.execute(
        "SELECT object_key FROM service_source WHERE relation='cited'"
    ).fetchall() == [(encode(["material", ref]),)]
    assert work(DEV, update(1, "accept"))[0]["ok"]
    assert not work(DEV, update(2, "submit", deliverable=ref))[0]["ok"]
