"""The product team sees operational evidence only after a day has closed."""

from contextlib import closing
import re
import sqlite3

import pytest
from helpers import ToolTurns
from morpheus.simulation import company
from morpheus.simulation.assistant import delegate
from morpheus.simulation.correspondence import Correspondence
from morpheus.simulation.storage import encode, set_clock
from morpheus.world import ledger, product
from test_simulation_correspondence import Service


@pytest.fixture
def db():
    with closing(sqlite3.connect(":memory:")) as db:
        company.generate(db, company.load_config(company.PRODUCT))
        ledger.install(db)
        product.install(db)
        set_clock(db, 1, 540)
        yield db


def test_closed_day_references_hide_private_fields_and_group_only_same_actor_and_target(db):
    service = Service()
    mail = Correspondence(db, service)
    uid = "t1sup-5"
    mid = mail.execute(uid, "send_mail", recipient="supops-1", subject="private", body="秘密")[
        "message_id"
    ]
    observations = list(service.observations)
    records = []

    def run(who, team, *calls):
        def capture(job, started):
            ledger.record_latest(db, job, 1, 1)
            product.capture(db, "harness", 1, job, len(job["records"]))
            product.capture(db, "harness", 1, job, len(job["records"]))

        job = delegate(
            db,
            who,
            "核对本人邮件",
            f"source-{len(records)}",
            ToolTurns(calls),
            work_id=team,
            mail=mail,
            on_action=capture,
        )
        assert not job.get("error")
        assert len(job["records"]) == len(calls)
        records.append(dict(day=1, job=job))

    read = ("read_mail", dict(message_id=mid))
    run(uid, "brief", read, ("read_mail", dict(message_id=mid.strip("<>"))), ("list_mail", {}))
    run("beng-6", "release", read, ("retrieve_memory", dict(query="秘密 71349 00zzz")))
    run("pleng-3", "harness", read)

    assert product.events(db, "harness", "pleng-3") == []
    assert product.origin(db, "event:D1-1@1") is None
    set_clock(db, 2, 540)
    team_events = product.events(db, "harness", "pleng-3")
    assert team_events == product.events(db, "harness", "engmgr-1")
    assert not product.events(db, "harness", uid)
    assert not product.events(db, "brief", uid)
    assert len(team_events) == 4
    assert all((e["day"], e["report_day"]) == (1, 2) for e in team_events)
    readings = [
        e["attributes"] for e in team_events if e["attributes"]["operation"] == "read_mail"
    ]
    assert len(readings) == 3 and all(r["inbox_only"] for r in readings)
    own = [r for r in readings if r["mail_relation"] == "sender"]
    assert len(own) == 2 and own[0] == own[1] and own[0]["same_target_count"] == 2
    [unrelated] = [r for r in readings if not r["mail_relation"]]
    assert (
        unrelated["same_target_count"] == 1
        and unrelated["target_group"] != own[0]["target_group"]
    )
    assert service.observations == observations

    body = product.report("harness", 2, records, information=True)["body"]
    assert (
        body == product.report("harness", 2, list(reversed(records)), information=True)["body"]
    )
    assert "event:" not in product.report("harness", 2, records)["body"]
    assert sorted(re.findall(r"event:D1-\d+@1", body)) == sorted(e["ref"] for e in team_events)
    for e in team_events:
        a = e["attributes"]
        [line] = [s for s in body.splitlines() if e["ref"] in s]
        assert a["component"] in line and a["release"] in line
        assert ("无匹配" in line) == (a["outcome"] == "no_match")
        expected = (
            (uid, "brief") if a.get("mail_relation") == "sender" else ("beng-6", "release")
        )
        assert product.origin(db, e["ref"]) == expected
    assert product.origin(db, "event:D1-1@2") is None
    public = (
        body
        + encode(team_events)
        + encode(db.execute("SELECT * FROM product_event").fetchall())
    )
    for private in (
        mid,
        "colleague.",
        "秘密",
        "private",
        "71349",
        uid,
        "beng-6",
        "source-",
        "No verified message",
    ):
        assert private not in public
    db.execute("DELETE FROM group_member WHERE uid='pleng-3' AND team='harness'")
    assert not product.events(db, "harness", "pleng-3")


def test_unavailable_revisions_do_not_leak_names_or_infer_business_failure(db):
    def capture(job, started):
        ledger.record_latest(db, job, 1, 1)
        product.capture(db, "harness", 1, job, len(job["records"]))

    ref = db.execute("SELECT ref FROM library_scope WHERE team='brief' LIMIT 1").fetchone()[0]
    job = delegate(
        db,
        "beng-6",
        "核对资料",
        "doc",
        ToolTurns([("read", dict(ref=ref))]),
        work_id="release",
        on_action=capture,
    )
    assert job["records"][0]["result"]["error"] == "Resource unavailable to this employee"
    set_clock(db, 2, 540)
    with pytest.raises(ValueError, match="current-day"):
        product.capture(db, "harness", 1, job, 1)
    [event] = product.events(db, "harness", "engmgr-1")
    assert ref not in encode(event) and event["attributes"]["outcome"] == "unavailable"
    assert event["ref"] == "event:D1-1@1" and "待核实" in event["text"]
