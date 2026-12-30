"""Audit records describe durable operations, independently of employee judgments."""

from contextlib import closing
from copy import deepcopy
import sqlite3

import pytest

from morpheus.simulation.snapshot import fingerprint
from morpheus.simulation.storage import encode
from morpheus.world import ledger
from morpheus.world.disclosure import WRITES


@pytest.fixture
def db():
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("PRAGMA foreign_keys=ON")
        ledger.install(db)
        yield db


def job(name, *receipts):
    identity = dict(employee="staff", delegation_id=name, work_id="team", release="release-2")
    rows = [
        dict(
            **identity,
            component="Tool",
            revision=1,
            tool=op,
            ok="error" not in result,
            args={},
            result=result,
        )
        for op, result in receipts
    ]
    return dict(**identity, revisions={"Tool": 1}, records=rows)


def test_completed_service_operations_replay_with_exact_versions_and_sources(db):
    samples = {
        "ask_information": dict(id=1, revision=1, reference="event:D1-1@1", status="sent"),
        "reply_information": dict(
            id=1, revision=2, request="exchange:1@1", reference="none", status="answered"
        ),
        "send_mail": dict(message_id="mail", status="delivered", inbox_confirmed=True),
        "post_message": dict(message=1, event_id="event"),
        "edit_document": dict(team="team", title="summary", revision=1, event_id="doc"),
        "book_meeting": dict(meeting=9, event_id="event"),
        "write_workspace": dict(space="team", filename="x.md", revision=1, sha="blob"),
        "share_workspace": dict(
            space="personal/staff", filename="x.md", recipient="peer", access="read"
        ),
        "open_issue": dict(number=2, state="open"),
        "comment_issue": dict(number=2, id=3),
        "commit_code": dict(commit="abc"),
        "open_pull": dict(number=1, commit="abc"),
        "review_pull": dict(number=1, id=4, commit="abc", state="COMMENT"),
        "publish_component": dict(component="Memory", release="release-3"),
        "propose_memory": dict(proposal="1", revision=1, status="pending"),
        "review_memory": dict(proposal="1", revision=2, status="published", release="release-4"),
        "review_improvement": dict(id=1, revision=2, component="Skill", status="defer"),
        "request_record": dict(request="ingress-log", team="continuity", status="pending"),
        "record_finding": dict(ticket="t1", revision=1, status="unknown", author="staff"),
    }
    assert samples.keys() == WRITES | {"record_finding"}
    batch = job("first", *samples.items())
    batch["records"][-1]["args"]["sources"] = "R1@1, R2@3"
    batch["error"] = "ValueError"
    ledger.record(db, batch, 1, 1)
    before = fingerprint(db)
    ledger.install(db)
    ledger.record(db, batch, 1, 1)
    assert fingerprint(db) == before
    counts = ledger.summary(db)
    assert counts["confirmed_writes"] == len(samples)
    assert counts["objects"] == len(samples) - 2
    assert counts["source_links"] == 7
    assert db.execute(
        "SELECT relation,version FROM service_source WHERE object_key=?",
        (encode(["exchange", 1]),),
    ).fetchall() == [("answered", "1")]
    assert db.execute(
        "SELECT relation,version FROM service_source WHERE object_key=?",
        (encode(["improvement", 1]),),
    ).fetchall() == [("reviewed", "1")]
    assert counts["writes_by_tool"] == dict.fromkeys(samples, 1)
    changed = job(
        "second",
        ("record_finding", dict(ticket="t1", revision=2, status="affected", author="staff")),
    )
    ledger.record(db, changed, 3, 1)
    assert db.execute("""SELECT day,turn,employee,delegation_id,ordinal,release,revision,version,state
                      FROM service_head WHERE tool='record_finding'""").fetchone() == (
        3,
        1,
        "staff",
        "second",
        1,
        "release-2",
        1,
        "2",
        "affected",
    )
    assert ledger.summary(db)["objects"] == len(samples) - 2
    assert ledger.summary(db)["confirmed_writes"] == len(samples) + 1


def test_confirmed_receipt_deduplication_and_conflicts_are_atomic(db):
    msg = ("post_message", dict(message=1, event_id="x"))
    first = job("a", msg)
    ledger.record(db, first, 1, 1)
    ledger.record(db, job("b", msg), 1, 2)
    result = ledger.summary(db)
    assert result["duplicate_receipts"] == result["confirmed_writes"] == 1
    before = fingerprint(db)
    amended = deepcopy(first)
    amended["records"][0]["result"]["message"] = 9
    with pytest.raises(ValueError, match="conflicting replay"):
        ledger.record(db, amended, 1, 1)
    changed = job(
        "c",
        ("post_message", dict(message=2, event_id="y")),
        ("post_message", dict(message=3, event_id="x")),
    )
    with pytest.raises(ValueError, match="conflicting external"):
        ledger.record(db, changed, 1, 2)
    assert fingerprint(db) == before


def test_unconfirmed_or_failed_operations_do_not_advance_state(db):
    bad = job(
        "failed",
        ("send_mail", dict(message_id="m", status="unknown", inbox_confirmed=False)),
        ("edit_document", dict(team="team", title="doc", revision=1, event_id=None)),
        ("send_mail", dict(message_id="m", status="delivered", inbox_confirmed=False)),
        ("commit_code", dict(error="no access")),
        ("open_pull", dict(number=1)),
    )
    ledger.record(db, bad, 1, 1)
    assert ledger.summary(db)["failed"] == 5
    assert ledger.summary(db)["confirmed_writes"] == 0
    assert not db.execute("SELECT * FROM service_head").fetchall()
    ledger.record(
        db,
        job(
            "confirmed",
            ("send_mail", dict(message_id="m", status="delivered", inbox_confirmed=True)),
        ),
        2,
        1,
    )
    assert ledger.summary(db)["confirmed_writes"] == 1


def test_listing_is_not_opening_and_retrieved_versions_are_not_overwritten(db):
    reads = job(
        "read",
        ("list_mail", dict(messages=[dict(message_id="m")])),
        ("read_mail", dict(message_id="m", opened=True, body="PRIVATE")),
        ("read_file", dict(ref="R1@1")),
        ("search_materials", dict(hits=[dict(ref="R1@2"), dict(ref="R2@1")])),
        ("read_messages", dict(messages=[dict(id=4)])),
        ("read_document", dict(team="team", title="doc", revision=3)),
    )
    ledger.record(db, reads, 1, 1)
    assert ledger.summary(db)["reads"] == 6
    assert ledger.summary(db)["source_links"] == 7
    assert db.execute(
        "SELECT relation FROM service_source WHERE object_key=? ORDER BY seq",
        (encode(["mail", "m"]),),
    ).fetchall() == [("listed",), ("returned",)]
    assert db.execute(
        "SELECT object_key FROM service_source WHERE seq IN (3,4) ORDER BY seq,object_key"
    ).fetchall() == [(encode(["material", ref]),) for ref in ("R1@1", "R1@2", "R2@1")]
    assert "PRIVATE" not in str(db.execute("SELECT * FROM service_action").fetchall())


def test_revision_cannot_go_backwards_or_be_reused_with_different_content(db):
    old = ("record_finding", dict(ticket="case", revision=1, author="staff", status="unknown"))
    newer = ("record_finding", dict(ticket="case", revision=2, author="staff", status="affected"))
    ledger.record(db, job("newer", newer), 2, 1)
    before = fingerprint(db)
    with pytest.raises(ValueError, match="stale service revision"):
        ledger.record(db, job("old", old), 3, 1)
    with pytest.raises(ValueError, match="conflicting external"):
        ledger.record(db, job("ambiguous", (newer[0], dict(newer[1], status="unknown"))), 3, 1)
    assert fingerprint(db) == before


def test_memory_origin_is_not_the_latest_unrelated_release(db):
    batch = job("a", ("retrieve_memory", dict(entries=["private"])))
    batch["origins"] = {"Memory": {"published_in": "release-1"}}
    batch["revisions"]["Memory"] = 1
    batch["records"][0]["component"] = "Memory"
    ledger.record(db, batch, 2, 1)
    assert db.execute(
        "SELECT release,service_source.version FROM service_action JOIN service_source USING(seq)"
    ).fetchone() == ("release-2", "release-1")


@pytest.mark.parametrize("reconciliation", ["list_mail", "send_mail"])
def test_delayed_inbox_confirmation_retains_original_failure_and_counts_once(reconciliation):
    from helpers import company_db, ToolTurns
    from morpheus.simulation.assistant import delegate
    from morpheus.simulation.correspondence import Correspondence
    from test_simulation_correspondence import Service, LETTER, SENDER, READER

    with company_db() as db:
        ledger.install(db)
        service = Service()
        mail = Correspondence(db, service)

        def act(name, op, day):
            actor = READER if op == "list_mail" else SENDER
            params = {} if op == "list_mail" else LETTER
            batch = delegate(
                db, actor, "查验", name, ToolTurns([(op, params)]), work_id="continuity", mail=mail
            )
            ledger.record(db, batch, day, 1)
            return batch["records"][0]["result"]

        service.offline = True
        missing = act("send", "send_mail", 1)
        assert missing["status"] == "unknown"
        assert act("retry", "send_mail", 1) == missing
        initial = ledger.summary(db)
        assert initial["late_confirmed"] == initial["confirmed_writes_including_late"] == 0
        service.offline = False
        act("check", reconciliation, 2)
        act("list-again", "list_mail", 3)
        assert service.attempts == 1
        after = fingerprint(db)
        counts = ledger.summary(db)
        assert counts == ledger.summary(db) and fingerprint(db) == after
        assert counts["failed"] == 2 and counts["confirmed_writes_including_late"] == 1
        if reconciliation == "list_mail":
            assert counts["late_confirmed"] == 1 and counts["confirmed_writes"] == 0
            assert counts["late_mail"] == [
                dict(
                    message_id=missing["message_id"],
                    sender=SENDER,
                    recipient=READER,
                    delegation_id="send",
                    ordinal=1,
                    day=1,
                    turn=1,
                    release="release-1",
                )
            ]
        else:
            assert counts["late_confirmed"] == 0 and counts["confirmed_writes"] == 1
