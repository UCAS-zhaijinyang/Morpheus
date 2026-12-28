"""Exercise real Radicale HTTP requests, per-user calendar rights and isolated tenants."""

from datetime import timezone
import json

import pytest
import vobject

from morpheus.simulation.calendar_service import local_calendar


def test_caldav_meeting_is_visible_only_on_participant_calendars():
    people = ["supops-1", "incmd-1", "beng-6"]
    with local_calendar(people) as calendar:
        topic = "跨团队周会，复核材料"
        result = calendar.book("supops-1", ["incmd-1", "incmd-1"], 6, 560, 15, topic)
        event_id = result["event_id"]
        assert result == dict(
            event_id=event_id,
            organizer="supops-1",
            attendees=["incmd-1", "supops-1"],
            day=6,
            minute=560,
            duration=15,
            topic=topic,
        )
        assert json.loads(json.dumps(result)) == result
        for user in people[:2]:
            assert calendar.read(user, event_id) == result
        assert "error" in calendar.read("beng-6", event_id)
        assert "error" in calendar.read("outsider", event_id)
        path = f"/supops-1/work/{event_id}.ics"
        status, raw = calendar._request("supops-1", "GET", path)
        assert status == 200
        event = vobject.readOne(raw.decode()).vevent
        assert (
            event.dtstart.value.astimezone(timezone.utc).isoformat() == "2026-01-12T01:20:00+00:00"
        )
        # CalDAV itself rejects a participant using another employee's calendar URL.
        assert calendar._request("incmd-1", "GET", path)[0] == 403
        assert calendar.book("supops-1", people[:2], 6, 560, 15, topic) == result
    assert "error" in calendar.read("supops-1", event_id)
    with local_calendar(people) as independent:
        assert "error" in independent.read("supops-1", event_id)


def test_partial_booking_can_be_retried_without_replacing_already_verified_events(monkeypatch):
    with local_calendar(["alice", "bob"]) as calendar:
        request = calendar._request

        def failure(uid, method, path, body=None):
            if uid == "bob" and method == "PUT":
                return 503, b""
            return request(uid, method, path, body)

        monkeypatch.setattr(calendar, "_request", failure)
        first = calendar.book("alice", ["bob"], 1, 600, 15, "复核")
        assert "error" in first and first["verified"] == ["alice"]
        monkeypatch.setattr(calendar, "_request", request)
        again = calendar.book("alice", ["bob"], 1, 600, 15, "复核")
        assert again["event_id"] == first["event_id"] and "error" not in again
        assert calendar.read("bob", again["event_id"]) == again
        assert "error" in calendar.book("alice", ["outsider"], 1, 600, 15, "无效")
        assert "error" in calendar.book("alice", [], 1, 1430, 15, "跨日")
        assert "error" in calendar.read("alice", "../bob/file")


def test_calendar_rejects_ambiguous_or_invalid_employee_ids():
    for users in ([], ["alice", "ALICE"], ["../someone"], ["a:b"]):
        with pytest.raises(ValueError, match="employee IDs"):
            with local_calendar(users):
                pytest.fail("invalid tenant was started")


@pytest.mark.parametrize("failure", [{"error": "No readable calendar entry"}, {"day": 2}, None])
def test_failed_calendar_lookup_records_failure_and_replays_without_losing_booking(failure):
    from helpers import ToolTurns, company_db
    from morpheus.simulation.assistant import delegate
    from morpheus.simulation.collaboration import Collaboration
    from morpheus.simulation.recording import Tape
    from morpheus.simulation.services import ServiceCalls

    class Calendar:
        def book(self, *args):
            return {"event_id": "calendar-event"}

        def read(self, *args):
            return failure

    def run(tape, calendar):
        with company_db() as db:
            collab = Collaboration(db, calendar=ServiceCalls(tape, "CalDAV", calendar))
            meeting = dict(team="continuity", day="2", minute="560", duration="15", topic="复核")
            turns = ToolTurns([("book_meeting", meeting), ("list_calendar", {"day": "2"})])
            job = delegate(
                db, "incmd-1", "核对日程", "check", turns, work_id="continuity", extensions=[collab]
            )
            assert "error" not in job and len(collab.calendar("incmd-1", 2)) == 1
            booked, lookup = job["records"]
            assert booked["ok"] and not lookup["ok"]
            assert lookup["result"] == {"error": "Unconfirmed CalDAV read"}
            return job["records"]

    live = Tape()
    result = run(live, Calendar())
    replay = Tape(live.entries)
    assert run(replay, None) == result and replay.position == len(live.entries)
