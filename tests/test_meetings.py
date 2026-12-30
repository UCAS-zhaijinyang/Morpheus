"""Project discussions can suggest changes, but cannot order work or publish revisions."""

from contextlib import closing
import json
import sqlite3
from types import SimpleNamespace

import pytest
from helpers import ToolTurns
from morpheus.simulation import company, meetings, requests
from morpheus.simulation.collaboration import Collaboration
from morpheus.simulation.correspondence import Correspondence
from morpheus.simulation.recording import Tape
from morpheus.simulation.runtime import Office, summarize
from morpheus.simulation.storage import encode
from morpheus.simulation.workspace import Workspace


class Staff(ToolTurns):
    def __init__(self, propose=False, invalid=False):
        super().__init__([])
        self.propose, self.invalid = propose, invalid
        self.frames = []

    def choose(self, prompt, *, response_format):
        frame = json.loads(prompt.splitlines()[-1])
        if "receipts" in frame:
            return encode(dict(decision="accept", summary="核对", follow_up=""))
        uid = frame["employee"]["id"]
        if "stage" in frame:
            self.frames.append(frame)
            if frame["stage"] == "minutes":
                assert frame["employee"] == {"id": uid}
                assert "requests" not in frame and "previous_minutes" not in frame
            assert all("basis" not in row for row in frame["discussion"])
            answer = dict(text="按原计划核对")
            fields = response_format["json_schema"]["schema"]["properties"]
            if "proposal" in fields:
                assert uid == "beng-6" and frame["team"] == "release"
                basis = frame["employee"]["recent"][0]["id"]
                answer.update(
                    proposal=dict(
                        component="Skill",
                        basis=-1 if self.invalid else basis,
                        problem="共享规程没有交接项",
                        change="规程补上交付版本核对",
                    )
                )
            if "opinion" in fields:
                assert uid == "engmgr-1" and frame["stage"] == "reply"
                answer.update(
                    opinion=dict(author="beng-6", decision="defer", rationale="需先查阅规程")
                )
            return encode(answer)
        work = (
            self.propose
            and uid == "beng-6"
            and frame["clock"]["day"] == 1
            and frame["clock"]["minute"] == 540
        )
        if work:
            self.calls = iter([("load_skill", {})])
        return encode(
            dict(
                action="delegate" if work else "wait",
                project="release" if work else "",
                request="阅读规程" if work else "",
                reason="按职责",
                follow_up=None,
                review=False,
            )
        )


def office(db, tmp, tape, engine):
    company.generate(db, company.load_config(company.ENTERPRISE))
    files, collab = Workspace(db, tmp), Collaboration(db)
    services = SimpleNamespace(
        files=files, collab=collab, mail=Correspondence(db, None), extensions=(files, collab)
    )
    return Office(db, services, tape, engine)


def test_three_meetings_leave_the_entire_workday_available(tmp_path):
    tape, staff = Tape(), Staff()
    with closing(sqlite3.connect(":memory:")) as db:
        sim = office(db, tmp_path / "live", tape, staff)
        options = dict(
            days=4, rounds=2, roster=sorted(sim.staff), workers=8, coordination=[[1, "review"]]
        )
        events = sim.run(**options)
        stats = summarize(db, events)
        assert stats["opportunities"] == 64 and stats["status"] == {"wait": 64}
        assert (
            not stats["delegations"] and not stats["calls"] and not requests.summary(db)["created"]
        )
        assert stats["meetings"]["status"] == {"held": 3}
        assert not stats["meetings"]["suggestions"]
        assert sum(len(e["participants"]) * 2 + 1 for e in events if "participants" in e) == len(
            staff.frames
        )
        for e in events:
            if "view" in e:
                view = e["view"]
                visible = view["coordination"]["minutes"]
                assert set(visible) <= set(view["employee"]["projects"])
                assert bool(visible) == ((e["day"], e["round"]) >= (3, 2))
    with closing(sqlite3.connect(":memory:")) as db:
        replay = Tape(tape.entries)
        assert office(db, tmp_path / "replay", replay, None).run(**options) == events
        assert replay.position == len(tape.entries)


@pytest.mark.parametrize("invalid", [False, True])
def test_review_needs_real_evidence_and_offers_no_publish_shortcut(tmp_path, invalid):
    staff = Staff(True, invalid)
    with closing(sqlite3.connect(":memory:")) as db:
        sim = office(db, tmp_path, Tape(), staff)
        events = sim.run(
            3, 2, ["engmgr-1", "beng-6", "pleng-3"], workers=1, coordination=[[1, "review"]]
        )
        extra = meetings.summary(db, events)
        assert extra["status"] == {"meeting_error" if invalid else "held": 1}
        assert extra["suggestions"] == ({} if invalid else {"Skill": 1})
        assert extra["opinions"] == ({} if invalid else {"defer": 1})
        assert db.execute("select count(*) from harness_release").fetchone() == (1,)
        assert requests.summary(db)["created"] == 0


def test_a_calendar_conflict_cannot_fabricate_decisions(tmp_path):
    staff = Staff()
    with closing(sqlite3.connect(":memory:")) as db:
        sim = office(db, tmp_path, Tape(), staff)
        book = next(t for t in sim.svc.collab.tools("engmgr-1") if t.__name__ == "book_meeting")
        assert "meeting" in book("release", "3", "600", "25", "培训")
        events = sim.run(
            3, 2, ["engmgr-1", "beng-6", "pleng-3"], workers=1, coordination=[[1, "review"]]
        )
        assert meetings.summary(db, events)["status"] == {"conflict": 1}
        assert not staff.frames
        assert not meetings.latest(db, "engmgr-1")


def test_only_change_protocol_at_real_branch_boundaries():
    cfg = company.load_config(company.ENTERPRISE)
    meetings.validate([[1, "off"], [4, "business"]], 6, 2, cfg, {1, 4})
    for policy in (
        [[2, "off"]],
        [[1, "off"], [1, "review"]],
        [[1, "vote"]],
        [[1, "review"], [4, "off"], [1, "review"]],
    ):
        with pytest.raises(ValueError, match="boundary"):
            meetings.validate(policy, 6, 2, cfg, {1, 4})


def test_publication_pin_and_use_are_separate_from_meeting_activity(tmp_path):
    from morpheus.evaluation import coordination_outcomes
    from morpheus.simulation.assistant import delegate
    from morpheus.simulation.maintenance import Maintenance

    with closing(sqlite3.connect(":memory:")) as db:
        sim = office(db, tmp_path, Tape(), Staff())
        sim.run(1, 2, ["engmgr-1", "beng-6"], workers=1, coordination=[[1, "off"]])

        def job(uid, tag, calls):
            return dict(
                day=2,
                job=delegate(
                    db,
                    uid,
                    "核对规程",
                    tag,
                    ToolTurns(calls),
                    work_id="release",
                    extensions=[Maintenance(db)],
                ),
            )

        definition = encode(dict(name="交付核对", checks=["检查来源"]))
        publish = ("publish_component", dict(name="Skill", base="release-1", definition=definition))
        earlier = job("beng-6", "before", [("load_skill", {})])
        changed = job("engmgr-1", "publish", [publish])
        unused = job("engmgr-1", "idle", [])
        later = job("beng-6", "after", [("load_skill", {})])
        events = [earlier, changed, unused, later, dict(later, kind="meeting")]
        result = coordination_outcomes(db, events, after=1)
        assert result["published_components"] == [
            dict(
                release="release-2",
                component="Skill",
                publisher="engmgr-1",
                pinned=2,
                activated=1,
                peers=["beng-6"],
            )
        ]
        assert not coordination_outcomes(db, events, after=2)["published_components"]


def test_private_meeting_history_separates_no_matches_from_actual_failures():
    from morpheus.simulation.meetings import _recent_facts
    from morpheus.simulation.storage import encode

    raw = encode(
        dict(
            receipts=[dict(operation="write", result="private title")],
            failures=[
                dict(
                    operation="retrieve_memory", error="No matching shared memory", target="private"
                ),
                dict(operation="search", error="No matching readable materials", target="private"),
                dict(operation="retrieve_memory", error="Invalid tool arguments", target="private"),
                dict(
                    operation="read",
                    error="Resource unavailable to this employee",
                    target="private",
                ),
            ],
        )
    )
    assert _recent_facts(raw, False) == dict(
        operations=["write"], failures=["retrieve_memory", "search", "retrieve_memory", "read"]
    )
    assert _recent_facts(raw, True) == dict(
        operations=["write"],
        no_matches=["retrieve_memory", "search"],
        failures=["retrieve_memory", "read"],
    )


@pytest.mark.parametrize("enabled", [False, True])
def test_meeting_reads_the_private_receipt_with_its_original_protocol(tmp_path, enabled):
    class Lookup(Staff):
        def choose(self, prompt, *, response_format):
            raw = super().choose(prompt, response_format=response_format)
            if json.loads(raw).get("action") == "delegate":
                self.calls = iter([("retrieve_memory", {"query": "CS-101"})])
            return raw

    options = dict(
        days=3,
        rounds=2,
        roster=["engmgr-1", "beng-6", "pleng-3"],
        workers=1,
        coordination=[[1, "review"]],
        enterprise_from=1,
        **({"meeting_results_from": 1} if enabled else {}),
    )
    staff, tape = Lookup(propose=True), Tape()
    with closing(sqlite3.connect(":memory:")) as db:
        events = office(db, tmp_path / "office", tape, staff).run(**options)
    private = [
        frame["employee"]["recent"][0]
        for frame in staff.frames
        if frame["employee"]["id"] == "beng-6" and frame["stage"] == "prepare"
    ]
    assert len(private) == 1
    assert private[0]["failures"] == ([] if enabled else ["retrieve_memory"])
    assert private[0].get("no_matches") == (["retrieve_memory"] if enabled else None)
    assert not any("no_matches" in encode(frame["discussion"]) for frame in staff.frames)
    with closing(sqlite3.connect(":memory:")) as db:
        replay = Tape(tape.entries)
        assert office(db, tmp_path / "replay", replay, None).run(**options) == events
        assert replay.position == len(tape.entries)
