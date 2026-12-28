"""Employee intentions persist independently of bounded recall and service success."""

import json

import pytest

from helpers import company_db
from morpheus.simulation import employees, releases
from morpheus.simulation.snapshot import employee_view
from morpheus.simulation.storage import encode, set_clock


def review(note="", **kwargs):
    return dict(decision="accept", summary="已查看回执", follow_up=note, **kwargs)


def test_intentions_survive_recall_and_wait_and_close_only_on_explicit_review():
    with company_db() as db:
        employees.install(db)
        db.execute(
            "CREATE TABLE experience(id INTEGER PRIMARY KEY,uid,team,day,minute,summary,follow_up)"
        )
        uid, team = "t1sup-5", "continuity"
        set_clock(db, 1, 540)
        releases.begin(db, uid, team, "first")
        employees.apply_review(db, uid, team, "first", review("等待同事提供明细"))
        for i in range(8):
            employees.remember(db, uid, team, f"其他事项 {i}", "")
        assert len(employees.recall(db, uid, "")) == 6
        [intent] = employees.commitments(db, uid)
        assert intent["source"] == "first" and intent["follow_up"] == "等待同事提供明细"
        assert not employees.commitments(db, "sre-3")
        view = dict(employee=employee_view(db, uid), commitments=[intent])
        waiting = dict(action="wait", project="", request="", reason="尚未收到回复")
        assert employees.decide(view, lambda p: encode(waiting)) == waiting
        set_clock(db, 2, 540)
        releases.begin(db, uid, team, "second")
        employees.apply_review(db, uid, team, "second", review())
        assert employees.commitments(db, uid) == [intent]
        releases.begin(db, uid, team, "third")
        employees.apply_review(db, uid, team, "third", review("核实影响范围", close=["first"]))
        assert [x["source"] for x in employees.commitments(db, uid)] == ["third"]
        row = db.execute(
            "SELECT status,closed_by,closed_day FROM employee_commitment WHERE source='first'"
        ).fetchone()
        assert row == ("closed", "third", 2)


def test_review_cannot_close_another_employee_or_project_and_revocation_hides_notes():
    with company_db() as db:
        employees.install(db)
        set_clock(db, 1, 540)
        teams = [("t1sup-5", "continuity"), ("sre-3", "continuity"), ("t1sup-5", "brief")]
        for i, (uid, team) in enumerate(teams):
            releases.begin(db, uid, team, f"start-{i}")
            employees.apply_review(db, uid, team, f"start-{i}", review("后续关注"))
        releases.begin(db, "t1sup-5", "continuity", "finish")
        for other in ("start-1", "start-2"):
            with pytest.raises(ValueError, match="open commitment"):
                employees.apply_review(
                    db, "t1sup-5", "continuity", "finish", review(close=["start-0", other])
                )
            assert len(employees.commitments(db, "t1sup-5")) == 2
        with pytest.raises(ValueError, match="review source"):
            employees.apply_review(db, "sre-3", "continuity", "finish", review("未授权"))
        db.execute("DELETE FROM group_member WHERE uid='t1sup-5' AND team='brief'")
        assert [c["source"] for c in employees.commitments(db, "t1sup-5")] == ["start-0"]


def test_review_records_exact_visible_receipt_and_validates_optional_closure():
    with company_db() as db:
        view = dict(
            employee=employee_view(db, "t1sup-5"),
            commitments=[
                dict(source="c1", project="brief"),
                dict(source="c2", project="continuity"),
            ],
        )
        plan = dict(project="brief", request="核实反馈")
        record = dict(tool="read_file", ok=True, result=dict(content="甲" * 1250 + "未展示片段"))
        job = dict(answer="已阅读", records=[record])
        visible = employees.review_input(view, plan, job)
        [receipt] = visible["receipts"]
        assert receipt["visible_chars"] == len(receipt["result"]) == 1200
        assert receipt["total_chars"] == len(encode(record["result"]))
        assert "未展示片段" not in encode(visible)
        assert visible["commitments"] == [view["commitments"][0]]

        def choose(prompt):
            assert json.loads(prompt.splitlines()[-1]) == visible
            return encode(review(close=["c1"]))

        assert employees.evaluate(view, plan, job, choose) == review(close=["c1"])
        assert employees.evaluate(view, plan, job, lambda p: encode(review())) == review()
        for invalid in ("c1", ["c1", "c1"], ["c2"], [1], None):
            with pytest.raises(ValueError, match="open commitment"):
                employees.evaluate(view, plan, job, lambda p: encode(review(close=invalid)))
