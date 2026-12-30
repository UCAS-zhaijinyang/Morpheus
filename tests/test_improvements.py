"""Public proposals carry across days. Only explicit, authorized work changes their status."""

from contextlib import closing
from itertools import count
import sqlite3

import pytest
from helpers import ToolTurns
from test_meetings import Staff, office

from morpheus.simulation import improvements, releases
from morpheus.simulation.assistant import delegate
from morpheus.simulation.maintenance import Maintenance
from morpheus.simulation.recording import Tape
from morpheus.simulation.snapshot import fingerprint
from morpheus.simulation.storage import encode, set_clock, state
from morpheus.world import ledger


LEAD, DEV, PEER = "engmgr-1", "beng-6", "pleng-3"
OPTIONS = dict(
    days=4,
    rounds=2,
    roster=[LEAD, DEV, PEER],
    workers=1,
    coordination=[[1, "review"]],
    enterprise_from=1,
)


def test_public_appendix_preserves_original_minutes_and_reaches_only_maintainer(tmp_path):
    staff, tape = Staff(propose=True), Tape()
    with closing(sqlite3.connect(":memory:")) as db:
        events = office(db, tmp_path / "live", tape, staff).run(**OPTIONS)
        (session,) = [e for e in events if e.get("kind") == "meeting"]
        raw = session["contributions"][-1]["text"]
        assert raw == "按原计划核对"
        appendix = session["improvement_appendix"]
        assert "规程补上交付版本核对" in appendix and "需先查阅规程" in appendix
        assert "basis" not in appendix
        assert session["job"]["records"][0]["args"]["body"] == raw + appendix
        assert all(("archives" in f) == (f["stage"] != "minutes") for f in staff.frames)
        active = improvements.pending(db, LEAD)
        (item,) = active["release"]
        assert item["status"] == "pending" and item["revision"] == 1
        assert item["opinions"] == [dict(reviewer=LEAD, decision="defer", rationale="需先查阅规程")]
        assert item["minutes_ref"] == session["minutes_ref"] and "basis" not in item
        for e in events:
            if "view" in e:
                eligible = (e["day"], e["round"]) >= (3, 2) and e["uid"] == LEAD
                assert e["view"]["coordination"]["improvements"] == (active if eligible else {})
        assert not improvements.pending(db, DEV) and not improvements.pending(db, PEER)
        assert releases.release(db)["release"] == "release-1"
        assert improvements.summary(db, after=3) == dict(
            proposed=0, decisions={}, pending_end=1, published=[]
        )
        initial = fingerprint(db)
    with closing(sqlite3.connect(":memory:")) as db:
        replay = Tape(tape.entries)
        assert office(db, tmp_path / "replay", replay, None).run(**OPTIONS) == events
        assert replay.position == len(tape.entries) and fingerprint(db) == initial


def test_no_suggestion_is_created_from_invalid_or_legacy_speech(tmp_path):
    for invalid in (True, False):
        with closing(sqlite3.connect(":memory:")) as db:
            sim = office(db, tmp_path / str(invalid), Tape(), Staff(True, invalid))
            events = sim.run(**dict(OPTIONS, enterprise_from=1 if invalid else None))
            assert not any("improvement_appendix" in e for e in events)
            if invalid:
                assert not improvements.pending(db, LEAD)
            else:
                assert not db.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='harness_improvement'"
                ).fetchone()


@pytest.fixture
def meeting(tmp_path):
    with closing(sqlite3.connect(":memory:")) as db:
        office(db, tmp_path, Tape(), Staff(True)).run(**OPTIONS)
        serial = count()

        def work(*calls):
            tag = f"decision-{next(serial)}"
            return delegate(
                db,
                LEAD,
                "按本人决定办理",
                tag,
                ToolTurns(calls),
                work_id="release",
                extensions=(Maintenance(db), improvements.Review(db, "release", tag)),
                on_action=lambda job, _: ledger.record_latest(db, job, state(db)["day"], 1),
            )["records"]

        yield db, work


def review(action, base="1", **kw):
    args = dict(id="1", base=base, decision=action, reason="核对共享规程")
    return "review_improvement", {**args, **kw}


def test_project_and_publication_grants_are_checked_at_mutation_time(meeting):
    db, _ = meeting
    releases.begin(db, DEV, "release", "wrong-user")
    unable = improvements.Review(db, "release", "wrong-user")
    assert not unable.tools(DEV) and not unable.tools(PEER)
    assert not improvements.Review(db, "brief", "wrong-user").tools(LEAD)
    assert "error" in unable.tools(LEAD)[0](**review("defer")[1])
    releases.begin(db, LEAD, "release", "review")
    (operation,) = improvements.Review(db, "release", "review").tools(LEAD)
    db.execute("DELETE FROM publisher WHERE employee=? AND name='Skill'", (LEAD,))
    assert "error" in operation(**review("decline")[1])
    assert not improvements.pending(db, LEAD)
    assert improvements.summary(db)["pending_end"] == 1


@pytest.mark.parametrize("disposition", ["decline", "development"])
def test_deferral_stays_visible_and_disposition_does_not_publish(meeting, disposition):
    db, work = meeting
    actions = work(
        review("defer", reason="file:personal/beng-6:private@1"),
        review("approve"),
        review("evaluate"),
        review("decline"),
        review("defer", "2", reason="待核对兼容性"),
    )
    assert [a["ok"] for a in actions] == [False, False, True, False, True]
    set_clock(db, 5, 540)
    improvements.install(db)
    (item,) = improvements.pending(db, LEAD)["release"]
    assert item["reason"] == "待核对兼容性" and item["revision"] == 3
    first, late = work(review(disposition, "3"), review("evaluate", "4"))
    assert first["ok"] and not late["ok"]
    assert not improvements.pending(db, LEAD)
    assert releases.release(db)["release"] == "release-1"
    assert improvements.summary(db, after=4) == dict(
        proposed=0, decisions={disposition: 1}, pending_end=0, published=[]
    )
    assert db.execute("SELECT count(*) FROM work_request").fetchone() == (0,)


def test_marking_published_requires_a_later_changed_component_and_matching_receipt(meeting):
    db, work = meeting

    def publish(name, base, definition):
        return "publish_component", dict(name=name, base=base, definition=encode(definition))

    original = releases.release(db)["components"]["Skill"]["definition"]
    results = work(
        review("published", release="release-1"),
        publish("Prompt", "release-1", dict(template="请确认可见版本")),
        review("published", release="release-2"),
        publish("Skill", "release-2", original),
        review("published", release="release-3"),
        publish("Skill", "release-3", dict(name="交付核对", checks=["确认交付版本"])),
        review("published", release="release-4"),
    )
    assert [r["ok"] for r in results] == [False, True, False, True, False, True, True]
    assert improvements.summary(db)["published"] == [
        dict(id=1, component="Skill", reviewer=LEAD, release="release-4")
    ]
    assert db.execute("""SELECT version,state FROM service_action
        WHERE tool='review_improvement' AND outcome='write'""").fetchall() == [("2", "published")]


def test_scheduler_rejects_prior_release_and_replays_later_explicit_maintenance(tmp_path):
    import json

    class Maintainer(Staff):
        def choose(self, prompt, *, response_format):
            frame = json.loads(prompt.splitlines()[-1])
            if frame.get("stage") == "prepare" and frame["employee"]["id"] == LEAD:
                return encode(dict(text="无其他建议", proposal=None))
            if "coordination" not in frame or frame["employee"]["id"] != LEAD:
                return super().choose(prompt, response_format=response_format)
            day, minute = frame["clock"]["day"], frame["clock"]["minute"]
            if (day, minute) == (1, 540):
                actions = [
                    (
                        "publish_component",
                        dict(
                            name="Skill",
                            base="release-1",
                            definition=encode(dict(name="值班", checks=["核对出处"])),
                        ),
                    )
                ]
            elif day == 3 and minute > 660:
                (item,) = frame["coordination"]["improvements"]["release"]
                assert item["revision"] == 1
                actions = [
                    review("published", release="release-2"),
                    review("defer", reason="下个工作日核实"),
                ]
            elif (day, minute) == (4, 540):
                (item,) = frame["coordination"]["improvements"]["release"]
                assert item["revision"] == 2 and item["reason"] == "下个工作日核实"
                actions = [
                    ("inspect_component", dict(name="Skill")),
                    (
                        "publish_component",
                        dict(
                            name="Skill",
                            base="release-2",
                            definition=encode(
                                dict(name="值班", checks=["核对出处", "核对交付版本"])
                            ),
                        ),
                    ),
                    review("published", "2", release="release-3"),
                ]
            else:
                return super().choose(prompt, response_format=response_format)
            self.calls = iter(actions)
            return encode(
                dict(
                    action="delegate",
                    project="release",
                    request="请按授权处理规程建议及版本",
                    reason="本人确认",
                    follow_up=None,
                    review=True,
                )
            )

    tape = Tape()
    with closing(sqlite3.connect(":memory:")) as db:
        sim = office(db, tmp_path / "live", tape, Maintainer(propose=True))
        events = sim.run(**OPTIONS)
        decisions = [
            r
            for e in events
            for r in e.get("job", {}).get("records", [])
            if r["tool"] == "review_improvement"
        ]
        assert [r["ok"] for r in decisions] == [False, True, True]
        assert improvements.summary(db, after=3)["published"] == [
            dict(id=1, component="Skill", reviewer=LEAD, release="release-3")
        ]
        assert not improvements.pending(db, LEAD)
        initial = fingerprint(db)
    with closing(sqlite3.connect(":memory:")) as db:
        replay = Tape(tape.entries)
        assert office(db, tmp_path / "replay", replay, None).run(**OPTIONS) == events
        assert fingerprint(db) == initial


def test_next_meeting_surfaces_existing_suggestions_to_authorized_maintainer_only(tmp_path):
    staff, tape = Staff(propose=True), Tape()
    with closing(sqlite3.connect(":memory:")) as db:
        events = office(db, tmp_path / "live", tape, staff).run(
            **dict(OPTIONS, days=6, fresh_context_from=1, project_state_from=1)
        )
        for frame in staff.frames:
            if frame["stage"] != "minutes":
                assert frame["work_request_total"] == 0
            if (frame["day"], frame["stage"], frame["employee"]["id"]) == (6, "prepare", LEAD):
                (item,) = frame["improvements"]
                assert item["day"] == 3 and item["status"] == "pending"
                assert "basis" not in item and item["component"] == "Skill"
            else:
                assert "improvements" not in frame
        assert sum(bool(f.get("improvements")) for f in staff.frames) == 1
        assert sum(e.get("kind") == "meeting" for e in events) == 2
        assert not improvements.summary(db)["decisions"]
        assert releases.release(db)["release"] == "release-1"
