"""Separate ordinary employee suggestions, reviewed releases and actual consumption."""

from contextlib import closing
import json
import sqlite3
from types import SimpleNamespace

import pytest
from helpers import ToolTurns
from morpheus.simulation import company, experience, releases
from morpheus.simulation.collaboration import Collaboration
from morpheus.simulation.correspondence import Correspondence
from morpheus.simulation.recording import Tape
from morpheus.simulation.runtime import Office
from morpheus.simulation.snapshot import employee_view
from morpheus.simulation.storage import encode
from morpheus.simulation.workspace import Workspace

LESSON = "核对切换时段需按切换前后拆分节点探测，保留时间基准。"


class Learning(ToolTurns):
    def __init__(self, decision):
        self.decision = decision
        super().__init__([])

    def choose(self, prompt, *, response_format):
        v = json.loads(prompt.splitlines()[-1])
        if "receipts" in v:
            return encode(dict(decision="accept", summary="确认", follow_up=""))
        uid = v["employee"]["id"]
        day, minute = v["clock"]["day"], v["clock"]["minute"]
        calls = []
        if day == 1 and minute == 540 and uid == "sre-3":
            calls = [("propose_memory", dict(note=LESSON)), ("propose_memory", dict(note=LESSON))]
        if day == 1 and minute > 540 and uid == "pleng-3":
            assert v["notifications"]["pending_memory_reviews"] == {"continuity": 1}
            args = dict(proposal="1", decision=self.decision, base="release-1")
            calls = [
                ("review_memory", args),
                ("list_memory_proposals", {}),
                ("review_memory", args),
                ("retrieve_memory", dict(query="continuity")),
            ]
        if day == 2 and minute == 540 and uid == "rellead-1":
            calls = [("retrieve_memory", dict(query="continuity"))]
        self.calls = iter(calls)
        return encode(
            dict(
                action="delegate" if calls else "wait",
                review=False,
                follow_up=None,
                project="continuity",
                request="核实方法" if calls else "",
                reason="按职责决定",
            )
        )


def simulate(db, root, agent, tape, *, receipts_from=1):
    company.generate(db, company.load_config(company.ENTERPRISE))
    files, collab = Workspace(db, root), Collaboration(db)
    svc = SimpleNamespace(
        files=files, collab=collab, mail=Correspondence(db, None), extensions=(files, collab)
    )
    sim = Office(db, svc, tape, agent)
    return sim.run(
        2, 2, ["sre-3", "pleng-3", "rellead-1"], workers=1, review_receipts_from=receipts_from
    )


@pytest.mark.parametrize("decision", ["publish", "reject"])
def test_real_release_cannot_be_approved_unseen_and_contacts_are_version_pinned(tmp_path, decision):
    tape = Tape()
    with closing(sqlite3.connect(":memory:")) as db:
        events = simulate(db, tmp_path / "start", Learning(decision), tape)
        proposed, reviewed, read = [e["job"] for e in events if "job" in e]
        assert proposed["records"][0]["ok"] and not proposed["records"][1]["ok"]
        assert not reviewed["records"][0]["ok"] and reviewed["records"][2]["ok"]
        assert LESSON not in reviewed["records"][-1]["result"]["entries"]
        assert (LESSON in read["records"][0]["result"]["entries"]) == (decision == "publish")
        assert len(employee_view(db, "pleng-3")["harness"]["practice_review"]) == 3
        assert "Memory" not in employee_view(db, "sre-3")["harness"]["can_publish"]
        assert LESSON not in encode(
            releases.visible_memory(
                db, "beng-6", releases.release(db)["components"]["Memory"]["definition"]
            )
        )
        report = experience.learning_summary(db)
        assert report["independently_reviewed"] == 1
        assert report["published"] == report["recalled"] == int(decision == "publish")
        if decision == "publish":
            assert report["proposals"][0]["readers"] == ["rellead-1"]
            assert report["head"] == "release-2" and reviewed["release"] == "release-1"
        else:
            assert report["head"] == "release-1"
        notices = [(e["uid"], row) for e in events for row in e["view"]["notifications"]["changes"]]
        expected = ["rellead-1", "sre-3"] if decision == "publish" else ["sre-3"]
        assert sorted(uid for uid, _ in notices) == expected
        for _, row in notices:
            assert row["sender"] == "pleng-3" and LESSON not in row["description"]
            answer = json.loads(row["description"])["review_memory"]
            assert answer["proposal"] == "1"
            assert answer["status"] == ("published" if decision == "publish" else "rejected")
        db.execute("DELETE FROM source_event WHERE kind='proposal'")
        with pytest.raises(ValueError, match="unobserved"):
            experience.learning_summary(db)
    with closing(sqlite3.connect(":memory:")) as db:
        replay = Tape(tape.entries)
        assert simulate(db, tmp_path / "replay", None, replay) == events
        assert experience.learning_summary(db) == report


@pytest.mark.parametrize("first", [None, 2])
def test_no_retroactive_rejection_notice(tmp_path, first):
    with closing(sqlite3.connect(":memory:")) as db:
        events = simulate(db, tmp_path, Learning("reject"), Tape(), receipts_from=first)
        assert not any(e["view"]["notifications"]["changes"] for e in events)


def test_learning_needs_an_independent_reviewer_and_never_elevates_a_proposer(tmp_path):
    with closing(sqlite3.connect(":memory:")) as db:
        simulate(db, tmp_path, Learning("reject"), Tape())
        releases.begin(db, "pleng-3", "continuity", "self-test")
        self_propose = experience.Experience(db, "self-test").tools("pleng-3")[0]
        assert "error" in self_propose("仅平台本人可审核，不应自行入库")
        assert not any(
            t.__name__ == "review_memory"
            for t in experience.Experience(db, "test").tools("t1sup-5")
        )
        assert db.execute("SELECT count(*) FROM publisher WHERE name='Memory'").fetchone() == (1,)
