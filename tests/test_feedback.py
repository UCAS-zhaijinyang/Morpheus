"""A request, a pending reply, and an actual reading are three different observations."""

from contextlib import closing
import json
import sqlite3
from types import SimpleNamespace

import pytest
from helpers import ToolTurns
from morpheus.simulation import company
from morpheus.simulation.collaboration import Collaboration
from morpheus.simulation.correspondence import Correspondence
from morpheus.simulation.recording import Tape
from morpheus.simulation.runtime import Office
from morpheus.simulation.snapshot import employee_view
from morpheus.simulation.storage import encode
from morpheus.simulation.workspace import Workspace
from morpheus.world import feedback
from scripts.audit_smoke import check_publications, check_visibility


class Worker(ToolTurns):
    def __init__(self, request=True):
        super().__init__([])
        self.request = request

    def choose(self, prompt, *, response_format):
        view = json.loads(prompt.splitlines()[-1])
        if "receipts" in view:
            return encode(dict(decision="wait", summary="收到回执", follow_up="等答复"))
        profile = view["employee"]
        catalog = profile.get("requestable_records", {})
        actions = []
        if profile["id"] == "sre-3" and self.request:
            if catalog.get("ingress-log", {}).get("status") == "available":
                actions = [
                    ("request_record", dict(key="ingress-log")),
                    ("request_record", dict(key="ingress-log")),
                ]
            elif catalog.get("tenant-check", {}).get("status") == "available":
                actions = [("request_record", dict(key="tenant-check"))]  # wrong project
        if profile["id"] == "rellead-1":
            actions = [
                ("read", dict(ref=k)) for k, v in profile["readable"].items() if "原始时间戳" in v
            ]
        self.calls = iter(actions)
        return encode(
            dict(
                action="delegate" if actions else "wait",
                review=False,
                follow_up=None,
                project="continuity",
                request="核实来源" if actions else "",
                reason="值班",
            )
        )


def simulate(tmp, db, engine, tape):
    cfg = company.load_config(company.ENTERPRISE)
    company.generate(db, cfg)
    files, collab = Workspace(db, tmp), Collaboration(db)
    services = SimpleNamespace(
        files=files, collab=collab, mail=Correspondence(db, None), extensions=(files, collab)
    )
    office = Office(db, services, tape, engine)
    assert "requestable_records" not in employee_view(db, "sre-3")
    return office.run(1, 2, ["sre-3", "rellead-1"], workers=1)


def test_request_is_scoped_delayed_deduplicated_and_replayable(tmp_path):
    tape = Tape()
    with closing(sqlite3.connect(":memory:")) as db, closing(sqlite3.connect(":memory:")) as day0:
        cfg = company.load_config(company.ENTERPRISE)
        company.generate(day0, cfg)
        events = simulate(tmp_path / "live", db, Worker(), tape)
        for e in events:
            if e["round"] == 1:
                assert "QY-310" not in encode(e)
                assert "tenant-check" not in encode(e)
        counts = feedback.summary(db)
        assert counts["triggered"] == counts["published"] == counts["read_by_peer"] == 1
        [receipt] = counts["receipts"]
        assert receipt["delivered_round"] == 2 and receipt["readers"] == ["rellead-1"]
        assert receipt["ref"] not in employee_view(db, "beng-6")["readable"]
        assert db.execute(
            "select count(*) from service_action where outcome='failed'"
        ).fetchone() == (2,)
        check_publications(db, day0, 1, 2, events)
        check_visibility(db, events)
        db.execute("UPDATE business_response SET body='伪造'")
        with pytest.raises(ValueError, match="responses"):
            check_publications(db, day0, 1, 2, events)
    with closing(sqlite3.connect(":memory:")) as db:
        replay = Tape(tape.entries)
        assert simulate(tmp_path / "replay", db, None, replay) == events
        assert replay.position == len(tape.entries)
    with closing(sqlite3.connect(":memory:")) as db:
        simulate(tmp_path / "quiet", db, Worker(False), Tape())
        assert feedback.summary(db)["triggered"] == 0


def test_invalid_feedback_configuration_fails_before_run():
    cfg = company.load_config(company.ENTERPRISE)
    cfg["operations"]["feedback"][0]["after"] = "not-a-real-source"
    with pytest.raises(ValueError, match="prerequisite"):
        company.validate(cfg)


def test_end_of_day_request_waits_for_next_clock_tick_and_survives_pending_audit(tmp_path):
    class Late(Worker):
        def choose(self, prompt, *, response_format):
            frame = json.loads(prompt.splitlines()[-1])
            if "receipts" not in frame:
                self.request = frame["clock"]["minute"] > 540
            return super().choose(prompt, response_format=response_format)

    with closing(sqlite3.connect(":memory:")) as db, closing(sqlite3.connect(":memory:")) as day0:
        cfg = company.load_config(company.ENTERPRISE)
        company.generate(day0, cfg)
        events = simulate(tmp_path, db, Late(), Tape())
        check_publications(db, day0, 1, 2, events)
        assert feedback.summary(db)["triggered"] == 1 and feedback.summary(db)["published"] == 0
        feedback.advance(db, 1, 2)
        assert feedback.summary(db)["published"] == 0
        from morpheus.simulation.storage import set_clock
        from morpheus.world import arrivals

        set_clock(db, 2, 540)
        arrivals.advance(db, cfg["growth"]["events"], 2, 1)
        feedback.advance(db, 2, 1)
        feedback.advance(db, 2, 1)
        assert feedback.summary(db)["published"] == 1
        assert len(arrivals.notices(db, "rellead-1", 2, 1)) == 2
        assert not arrivals.notices(db, "beng-6", 2, 1)
