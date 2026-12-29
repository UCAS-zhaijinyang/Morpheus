from helpers import ToolTurns, company_db

from morpheus.simulation.assistant import delegate
from morpheus.simulation.collaboration import Collaboration


def test_local_collaboration_has_separate_receipts_versions_and_calendars():
    with company_db() as db:
        svc = Collaboration(db)

        def run(uid, calls):
            team = "release" if uid == "beng-6" else "continuity"
            job = delegate(db, uid, "协作", uid, ToolTurns(calls), work_id=team, extensions=[svc])
            assert not job.get("error") and len(job["records"]) == len(calls)
            return job["records"]

        doc = dict(ref="doc:continuity:范围@0", text="v1")
        meeting = dict(team="continuity", day="2", minute="560", duration="15", topic="复核")
        a = run(
            "supops-1",
            [
                ("post_message", dict(destination="incmd-1", text="内部询问")),
                ("post_message", dict(destination="continuity", text="团队会议")),
                ("write", doc),
                ("book_meeting", meeting),
            ],
        )
        assert len(a) == 4 and all(x["ok"] for x in a)
        b = run(
            "incmd-1",
            [
                ("read_messages", {}),
                ("read_messages", {}),
                ("write", doc),
                ("write", dict(ref="doc:continuity:范围@1", text="v2")),
                ("read", dict(ref="doc:continuity:范围@1")),
                ("list_calendar", dict(day="2")),
                ("book_meeting", meeting),
            ],
        )
        assert len(b[0]["result"]["messages"]) == 2 and not b[1]["result"]["messages"]
        assert not b[2]["ok"] and b[3]["result"]["revision"] == 2
        assert (
            b[4]["result"]["body"] == "v1"
            and len(b[5]["result"]["meetings"]) == 1
            and not b[6]["ok"]
        )
        outsider = run("beng-6", [("read_messages", {}), ("write", doc), ("book_meeting", meeting)])
        assert not outsider[0]["result"]["messages"] and not any(r["ok"] for r in outsider[1:])
