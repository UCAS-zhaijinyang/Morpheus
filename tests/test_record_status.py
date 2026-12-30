"""Archive application receipts and employee requests have distinct visibility and histories."""

from contextlib import closing
from itertools import count
import sqlite3

import pytest
from helpers import ToolTurns
from morpheus.simulation import company, releases, requests
from morpheus.simulation.assistant import delegate
from morpheus.simulation.collaboration import Collaboration
from morpheus.simulation.storage import encode, set_clock, state
from morpheus.world import arrivals, feedback, ledger, provenance


@pytest.fixture
def records():
    cfg = company.load_config(company.ENTERPRISE)
    specs = cfg["operations"]["feedback"]
    with closing(sqlite3.connect(":memory:")) as db:
        company.generate(db, cfg)
        collab = Collaboration(db)
        for module in (ledger, provenance, arrivals, feedback, requests):
            module.install(db)
        serial = count()

        def invoke(uid, name, *, traceable=True, **kwargs):
            tag = f"job-{next(serial)}"
            ops = (
                collab,
                requests.WorkRequests(db, "continuity", tag, traceable=traceable),
                feedback.Records(db, specs, "continuity", traceable=traceable),
            )

            def record(job, started):
                ledger.record_latest(db, job, state(db)["day"], 1)
                feedback.queue(db, cfg["operations"], job["records"][-1], len(job["records"]))

            job = delegate(
                db,
                uid,
                "核对申请",
                tag,
                ToolTurns([(name, kwargs)]),
                work_id="continuity",
                extensions=ops,
                on_action=record,
            )
            assert "error" not in job
            return job["records"][0]["result"]

        set_clock(db, 1, 540)
        assert not feedback.status(db, specs, "sre-3")
        arrivals.advance(db, cfg["growth"]["events"], 1, 1)
        yield db, specs, invoke


def test_delivery_is_traceable_without_duplicating_an_application_or_read(records):
    db, specs, invoke = records
    key = "ingress-log"
    assert list(feedback.status(db, specs, "sre-3")) == [key]
    assert feedback.status(db, specs, "sre-3") == feedback.catalog(db, specs, "sre-3")
    assert invoke("sre-3", "request_record", key=key)["status"] == "pending"
    pending = feedback.status(db, specs, "incmd-1")[key]
    assert pending["requested_day"] == pending["requested_round"] == 1
    assert pending["status"] == "pending" and "ref" not in pending
    assert "QY-310" not in encode(pending)
    assert "error" in invoke("incmd-1", "request_record", key=key)
    assert not feedback.status(db, specs, "beng-6")

    set_clock(db, 2, 540)
    feedback.advance(db, 2, 1)
    delivered = feedback.status(db, specs, "incmd-1")[key]
    ref = delivered["ref"]
    assert delivered == dict(
        pending, status="delivered", ref=ref, delivered_day=2, delivered_round=1
    )
    assert feedback.catalog(db, specs, "incmd-1") == {}
    assert invoke("incmd-1", "request_record", traceable=False, key=key) == {
        "error": "No available record in this project"
    }
    duplicate = invoke("incmd-1", "request_record", key=key)
    assert duplicate["ref"] == ref and duplicate["status"] == "delivered" and "error" in duplicate
    assert "QY-310" not in encode(duplicate)
    feedback.advance(db, 2, 2)
    assert feedback.summary(db)["triggered"] == feedback.summary(db)["published"] == 1
    assert feedback.summary(db)["read"] == 0
    assert db.execute(
        "SELECT count(*) FROM service_action WHERE tool='request_record' AND outcome='write'"
    ).fetchone() == (1,)
    assert invoke("incmd-1", "list_work_requests")["requests"] == []
    assert "QY-310" in invoke("incmd-1", "read", ref=ref)["content"]
    assert feedback.summary(db)["read_by_peer"] == 1

    other = feedback.Records(db, specs, "brief", traceable=True).tools("sre-3")[0]
    assert ref not in encode(other(key))
    db.execute("DELETE FROM reader WHERE employee='incmd-1' AND ref=?", (ref,))
    assert key not in feedback.status(db, specs, "incmd-1")
    assert ref not in encode(invoke("incmd-1", "request_record", key=key))
    assert key in feedback.status(db, specs, "sre-3")


def test_full_work_request_history_and_empty_authoritative_scope(records):
    db, specs, invoke = records
    assert requests.totals(db, "sre-3")["continuity"] == 0
    assert "continuity" not in requests.totals(db, "beng-6")
    before = invoke("sre-3", "list_work_requests")
    assert before["complete"] and before["requests"] == [] and "Archive" in before["scope"]
    assert invoke("sre-3", "list_work_requests", traceable=False) == dict(
        team="continuity", requests=[]
    )
    invoke("incmd-1", "create_work_request", assignee="sre-3", objective="提供服务核查结论")
    invoke("sre-3", "update_work_request", id="1", base="1", action="decline", note="需授权")
    set_clock(db, 2, 540)
    assert requests.visible(db, "sre-3") == {}
    assert requests.totals(db, "sre-3")["continuity"] == 1
    [row] = invoke("sre-3", "list_work_requests")["requests"]
    assert [(v["revision"], v["status"]) for v in row["history"]] == [
        (1, "requested"),
        (2, "declined"),
    ]
    assert row["history"][1]["note"] == "需授权"
    assert "history" not in invoke("sre-3", "list_work_requests", traceable=False)["requests"][0]
    releases.begin(db, "sre-3", "continuity", "revoked")
    listing = requests.WorkRequests(db, "continuity", "revoked", traceable=True).tools("sre-3")[0]
    db.execute("DELETE FROM group_member WHERE uid='sre-3' AND team='continuity'")
    assert not feedback.status(db, specs, "sre-3")
    with pytest.raises(PermissionError):
        listing()
