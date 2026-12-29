"""Private project notes replace separate assignments and closure identifiers."""

import json
import pytest
from helpers import company_db
from morpheus.simulation import employees
from morpheus.simulation.runtime import initialize
from morpheus.simulation.snapshot import employee_view
from morpheus.simulation.storage import encode, set_clock


def test_note_survives_wait_and_limited_recall_until_explicitly_cleared():
    with company_db() as db:
        initialize(db, False, False)
        uid, team = "t1sup-5", "continuity"
        set_clock(db, 1, 540)
        employees.remember(db, uid, team, "已发信", "等同事提供明细")
        for i in range(8):
            employees.remember(db, uid, team, f"日常查询 {i}")
        assert len(employees.recall(db, uid, "")) == 6
        set_clock(db, 2, 540)
        employees.remember(db, uid, team, "尚未收到回复")
        assert employees.follow_ups(db, uid) == {team: "等同事提供明细"}
        assert not employees.follow_ups(db, "sre-3")
        employees.remember(db, uid, team, "收到回复", "核实范围")
        assert employees.follow_ups(db, uid) == {team: "核实范围"}
        employees.remember(db, uid, team, "已完成", "")
        assert not employees.follow_ups(db, uid)
        assert db.execute("SELECT count(*) FROM experience WHERE follow_up<>''").fetchone() == (2,)


def test_notes_and_recall_follow_membership_and_employee():
    with company_db() as db:
        initialize(db, False, False)
        set_clock(db, 1, 540)
        for uid, team in [("t1sup-5", "continuity"), ("sre-3", "continuity"), ("t1sup-5", "brief")]:
            employees.remember(db, uid, team, uid + team, team + "事项")
        assert len(employees.follow_ups(db, "t1sup-5")) == 2
        db.execute("DELETE FROM group_member WHERE uid='t1sup-5' AND team='brief'")
        assert employees.follow_ups(db, "t1sup-5") == {"continuity": "continuity事项"}
        assert [row["summary"] for row in employees.recall(db, "t1sup-5", "")] == [
            "t1sup-5continuity"
        ]


def test_review_shows_changes_and_counts_but_does_not_repeat_reads():
    with company_db() as db:
        view = dict(
            employee=employee_view(db, "t1sup-5"),
            follow_ups={"brief": "等回复", "continuity": "其他项目"},
        )
        plan = dict(project="brief", request="核实反馈")
        failed = dict(
            tool="read_file", interface="read", ok=False, result=dict(error="unavailable")
        )
        write = dict(tool="edit_document", interface="write", ok=True, result=dict(revision=1))
        job = dict(
            answer="已阅读",
            records=[
                dict(tool="read_file", ok=True, result=dict(content="原文")),
                failed,
                failed,
                write,
            ],
        )
        visible = employees.review_input(view, plan, job)
        assert visible["receipts"] == [
            dict(ordinal=4, operation="write", result=encode(write["result"]))
        ]
        assert visible["reads"] == 1 and visible["failures"] == [
            dict(operation="read", error="unavailable", count=2)
        ]
        assert "原文" not in encode(visible) and "其他项目" not in encode(visible)
        assert visible["prior_note"] == "等回复"
        review = dict(decision="accept", summary="已核实", follow_up="")

        def choose(prompt):
            assert json.loads(prompt.splitlines()[-1]) == visible
            return encode(review)

        assert employees.evaluate(visible, choose) == review
        with pytest.raises(ValueError, match="schema"):
            employees.evaluate(visible, lambda p: encode(dict(review, close=["x"])))
        for bad in ["true", 1, None, []]:
            with pytest.raises(ValueError):
                employees.decide(
                    view, lambda p: encode(dict(plan, action="delegate", reason="核实", review=bad))
                )
