"""Evidence publication follows the business clock and never supplies answers."""

from contextlib import closing

import pytest

from helpers import company_db
from morpheus.simulation.snapshot import fingerprint
from morpheus.simulation.storage import copy_db, set_clock
from morpheus.world import events


def test_initial_events_and_idempotent_append_only_corrections():
    with company_db(incident=True) as db:
        events.install(db)
        n = db.execute("SELECT count(*) FROM case_record WHERE issued=0").fetchone()[0]
        assert events.summary(db) == dict(published=n, initial=n, corrections=0)
        original = db.execute("SELECT * FROM evidence_event ORDER BY seq").fetchall()
        set_clock(db, 2, 540)
        events.advance(db, 2, 1)
        assert not events.notices(db, "t1sup-5", 3, 1)
        with pytest.raises(ValueError, match="clock"):
            events.advance(db, 3, 1)
        set_clock(db, 3, 540)
        events.advance(db, 3, 1)
        saved = fingerprint(db)
        events.install(db)
        events.advance(db, 3, 1)
        assert fingerprint(db) == saved
        assert events.summary(db) == dict(published=n + 1, initial=n, corrections=1)
        assert db.execute("SELECT * FROM evidence_event ORDER BY seq").fetchall()[:-1] == original


def test_only_current_grantees_get_metadata_on_arrival_and_no_future_labels():
    with company_db(incident=True) as db:
        events.install(db)
        set_clock(db, 3, 540)
        assert events.notices(db, "t1sup-5", 3, 1) == []
        events.advance(db, 3, 1)
        [notice] = events.notices(db, "t1sup-5", 3, 1)
        assert set(notice) == {"ref", "title", "revision", "ticket", "previous"}
        assert notice["revision"] == 2 and notice["previous"].endswith("@1")
        assert events.notices(db, "pleng-3", 3, 1) == [notice]
        assert events.notices(db, "incmd-1", 3, 1) == []
        db.execute("DELETE FROM reader WHERE ref=? AND employee='t1sup-5'", (notice["previous"],))
        assert events.notices(db, "t1sup-5", 3, 1) == [dict(notice, previous=None)]
        db.execute("DELETE FROM group_member WHERE uid='t1sup-5' AND team='continuity'")
        assert not events.notices(db, "t1sup-5", 3, 1)
        set_clock(db, 3, 750)
        events.advance(db, 3, 2)
        assert not events.notices(db, "pleng-3", 3, 2)
        assert not events.notices(db, "pleng-3", 3, 1)


def test_delayed_processing_retains_issue_date_and_replays_from_initial_snapshot():
    def trace(db):
        events.install(db)
        set_clock(db, 1, 540)
        events.advance(db, 1, 1)
        before = events.notices(db, "pleng-3", 1, 1)
        set_clock(db, 4, 540)
        events.advance(db, 4, 1)
        arrival = events.notices(db, "pleng-3", 4, 1)
        assert db.execute(
            "SELECT issued,day,turn FROM evidence_event WHERE previous IS NOT NULL"
        ).fetchall() == [(3, 4, 1)]
        assert not before and len(arrival) == 1
        return before, arrival, events.summary(db), fingerprint(db)

    with company_db(incident=True) as db, closing(copy_db(db)) as replay:
        assert trace(db) == trace(replay)
