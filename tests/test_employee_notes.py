"""Private project notes replace separate assignments and closure identifiers."""

import json
from types import SimpleNamespace

import pytest
from helpers import company_db
from morpheus.simulation import employees
from morpheus.simulation.collaboration import Collaboration
from morpheus.simulation.correspondence import Correspondence
from morpheus.simulation.runtime import initialize
from morpheus.simulation.snapshot import _meta, employee_view
from morpheus.simulation.storage import encode, set_clock
from morpheus.simulation.workspace import Workspace


def test_growth_progress_is_private_bounded_and_survives_cross_project_recall(tmp_path):
    with company_db() as db:
        initialize(db, False, False)
        uid = "t1sup-5"
        files, collab = Workspace(db, tmp_path), Collaboration(db)
        svc = SimpleNamespace(
            files=files, collab=collab, mail=Correspondence(db, None), extensions=(files, collab)
        )

        def observe():
            return employees.observe(db, svc, uid, [])

        set_clock(db, 1, 540)
        assert "project_progress" not in observe()
        config = _meta(db, "normal_config")
        config["growth"] = {}
        db.execute("UPDATE metadata SET value=? WHERE key='normal_config'", (encode(config),))
        assert observe()["project_progress"]["brief"] == {"last_action": "none"}
        job = dict(answer="答复", records=[])
        employees.remember(db, uid, "brief", "甲" * 500, "乙" * 500, job=job)
        employees.remember(db, "sre-3", "continuity", "同事的私有记录", "同事的等待条件")
        for i in range(8):
            employees.remember(db, uid, "continuity", str(i), job=job)
        set_clock(db, 2, 540)
        employees.remember(db, uid, "continuity", "等确认", "等同事确认后再复核")
        view = observe()
        progress = view["project_progress"]
        assert "同事的" not in encode(progress)
        past = progress["brief"]
        assert past["day"] == 1 and past["last_action"] == "delegate"
        assert past["memory_id"] not in {row["id"] for row in view["memory"]}
        assert past["summary"] == "甲" * 120 + "…"
        assert past["next_step_or_wait_for"] == "乙" * 120 + "…"
        assert view["follow_ups"]["brief"] == "乙" * 500
        current = progress["continuity"]
        assert current["day"] == 2 and current["last_action"] == "wait"
        assert current["next_step_or_wait_for"] == "等同事确认后再复核"
        assert "summary" not in current and current["memory_id"] == view["memory"][-1]["id"]
        employees.remember(db, uid, "brief", "异常", "", job=dict(job, error="ValueError"))
        past = observe()["project_progress"]["brief"]
        assert past["last_action"] == "assistant_error" and "next_step_or_wait_for" not in past
        db.execute("DELETE FROM group_member WHERE uid=? AND team='brief'", (uid,))
        assert "brief" not in observe()["project_progress"]


def test_only_growth_decisions_can_update_a_named_project_note():
    with company_db() as db:
        legacy = dict(employee=employee_view(db, "t1sup-5"), follow_ups={"brief": "原备忘"})
        view = dict(legacy, project_progress={"brief": {"last_action": "none"}})
        wait = dict(action="wait", project="brief", request="", reason="需确认范围")
        delegate = dict(wait, action="delegate", request="核实反馈", review=True)

        def decide(frame, plan):
            def choose(prompt):
                assert ("project_progress" in prompt) == (frame is view)
                assert json.loads(prompt.splitlines()[-1]) == frame
                return encode(plan)

            return employees.decide(frame, choose)

        for plan in (wait, delegate):
            assert decide(legacy, plan) == decide(view, plan) == plan
            with pytest.raises(ValueError, match="schema"):
                decide(legacy, dict(plan, follow_up="下一步"))
            for note in ("", "等确认后整理"):
                updated = dict(plan, follow_up=note)
                assert decide(view, updated) == updated
            for bad in (None, False, [], "甲" * 2049):
                with pytest.raises(ValueError, match="invalid employee text"):
                    decide(view, dict(plan, follow_up=bad))
            for team in ("", "not-a-member"):
                with pytest.raises(ValueError, match="requires project"):
                    decide(view, dict(plan, project=team, follow_up=""))
        job = dict(records=[], answer="已核实")
        assert "planned_follow_up" not in employees.review_input(view, delegate, job)
        visible = employees.review_input(view, dict(delegate, follow_up=""), job)
        assert visible["prior_note"] == "原备忘" and visible["planned_follow_up"] == ""
        review = dict(decision="revise", summary="信息不完整", follow_up="还需确认时间范围")
        assert employees.evaluate(visible, lambda _: encode(review)) == review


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
        assert visible["receipts"] == [dict(ordinal=4, operation="write", result=write["result"])]
        assert visible["reads"] == 1 and visible["failures"] == [
            dict(operation="read", target=None, error="unavailable", count=2)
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


def test_facts_keep_resource_failures_separate_even_after_wrong_employee_attribution():
    with company_db() as db:
        initialize(db, False, False)
        set_clock(db, 1, 540)
        uid, team = "incmd-1", "continuity"
        view = dict(employee=employee_view(db, uid))
        plan = dict(project=team, request="核对资料和协作文件", review=True)
        originals = list(view["employee"]["readable"])
        assert len(originals) == 2
        reads = [
            dict(
                tool="read_file",
                interface="read",
                ok=True,
                result=dict(ref=ref, content="仅供助手阅读的原件"),
            )
            for ref in originals
        ]

        def failed(ref):
            return dict(
                tool="read_workspace",
                interface="read",
                ok=False,
                requested_ref=ref,
                args=dict(
                    space="project/continuity", filename="范围", revision=ref.rsplit("@", 1)[1]
                ),
                result=dict(error="Missing file version"),
            )

        target = "file:project/continuity:范围@"
        first = failed(target + "1")
        second = failed(target + "2")
        job = dict(error="ValueError", answer="", records=reads + [first, first, second])
        facts = employees.operation_facts(job)
        assert facts["read_refs"] == dict.fromkeys(originals, 1)
        assert facts["failures"] == [
            dict(operation="read", target=target + "1", error="Missing file version", count=2),
            dict(operation="read", target=target + "2", error="Missing file version", count=1),
        ]
        assert facts["error"] == "ValueError" and "仅供助手" not in encode(facts)
        visible = employees.review_input(view, plan, job)
        assert all(visible[k] == v for k, v in facts.items())
        # A fallible employee is allowed to misremember. Their text must not change a receipt.
        employees.remember(db, uid, team, "误以为原件未读", f"{originals[0]} 版本错误", job=job)
        set_clock(db, 2, 540)
        [past] = employees.recall(db, uid, "")
        assert past["facts"] == facts and past["summary"] == "误以为原件未读"
        assert employees.follow_ups(db, uid)[team] == f"{originals[0]} 版本错误"
        assert not employees.recall(db, "sre-3", "")
        db.execute("DELETE FROM group_member WHERE uid=? AND team=?", (uid, team))
        assert not employees.recall(db, uid, "") and not employees.follow_ups(db, uid)


def test_receipts_exclude_payloads_and_distinguish_current_version_from_requested_alias():
    token = "file:project/brief:范围@"
    job = dict(
        answer="处理完成",
        records=[
            dict(
                tool="read_workspace",
                interface="read",
                requested_ref=token + "latest",
                ok=True,
                result=dict(ref=token + "3", citation=token + "3", text="正文不得进入回执"),
            ),
            dict(
                tool="list_mail",
                ok=True,
                result=dict(messages=[dict(message_id="<new@a>", subject="未读")]),
            ),
            dict(tool="read_mail", ok=True, result=dict(message_id="<old@a>", body="已读正文")),
            dict(tool="comment_issue", ok=True, result=dict(number=2, id=7, body="评论正文")),
            dict(
                tool="send_mail",
                ok=False,
                args=dict(recipient="sre-3", body="私密信件"),
                result=dict(error="undelivered"),
            ),
        ],
    )
    facts = employees.operation_facts(job)
    assert facts["read_refs"] == {token + "3": 1, "<old@a>": 1}
    assert facts["receipts"] == [
        dict(ordinal=4, operation="comment_issue", result=dict(number=2, id=7))
    ]
    [failure] = facts["failures"]
    assert failure["target"] == "sre-3" and failure["error"] == "undelivered"
    assert not any(text in encode(facts) for text in ("正文", "私密信件", "<new@a>", "latest"))


def test_explicit_review_is_additional_to_automatic_review():
    plan = dict(review=True)
    private = dict(tool="write_workspace", ok=True, args=dict(space="personal/user"))
    published = dict(tool="send_mail", ok=True)
    ordinary = dict(answer="已完成", records=[private])
    assert employees.review_reason({}, ordinary) is None
    assert employees.review_reason(plan, ordinary) == "requested"
    assert employees.review_reason(plan, dict(ordinary, records=[published])) == "shared_change"
    assert (
        employees.review_reason(plan, dict(ordinary, records=[published, dict(private, ok=False)]))
        == "exception"
    )


def test_review_and_memory_distinguish_search_bodies_from_listings_and_direct_reads():
    original, other = "R000000003@1", "R000000004@1"
    job = dict(
        answer="已核对",
        records=[
            dict(tool="read_file", ok=True, result=dict(ref=original, content="直读正文")),
            dict(
                tool="search_materials",
                ok=True,
                result=dict(
                    hits=[
                        dict(ref=original, content="直读正文"),
                        dict(ref=other, content="检索正文"),
                    ],
                    resources={"file:project/continuity:report.md@2": "目录标题"},
                ),
            ),
            dict(
                tool="read_messages",
                ok=True,
                result=dict(
                    messages=[
                        dict(citation="chat:7", text="消息正文"),
                        dict(citation="chat:8", text="另一条"),
                    ]
                ),
            ),
            dict(
                tool="search_materials",
                ok=False,
                result=dict(error="No matching readable materials"),
            ),
        ],
    )
    with company_db() as db:
        initialize(db, False, False)
        uid = "incmd-1"
        view = dict(employee=employee_view(db, uid))
        plan = dict(project="continuity", request="核对依据")
        review = employees.review_input(view, plan, job)
        employees.remember(db, uid, plan["project"], "个人判断", job=job)
        [past] = employees.recall(db, uid, "")
        for record in (review, past["facts"]):
            assert record["read_refs"] == {original: 1, "chat:7": 1, "chat:8": 1}
            assert record["search_refs"] == {original: 1, other: 1}
            assert not any(k in encode(record) for k in ("正文", "目录标题", "report.md", "另一条"))
