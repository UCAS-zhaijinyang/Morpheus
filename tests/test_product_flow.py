"""A controlled handoff from a business user to the shared Harness product team."""

from contextlib import closing, contextmanager
import json

from helpers import ToolTurns
from test_continuous_resume import restored
from test_memory_policy import QUERY
from test_simulation_correspondence import Service
from morpheus.simulation import checkpoint, company, normal, releases
from morpheus.simulation.recording import MailTransport
from morpheus.simulation.snapshot import open_snapshot
from morpheus.simulation.storage import encode
from scripts.audit_branches import audit

NOTE = "经验检索无匹配时，希望能按关键词在原授权范围内改查。"
DOC = "doc:harness:共享经验检索变更说明"


@contextmanager
def office(db, root, tape, engineers):
    with restored(db, root, tape, engineers) as services:
        services.mail.client = MailTransport(Service(), tape)
        yield services


class Staff(ToolTurns):
    def __init__(self, memory):
        super().__init__([])
        self.memory = memory

    def usage(self):
        return {"test_double": True}

    def choose(self, prompt, *, response_format):
        view = json.loads(prompt.splitlines()[-1])
        if "receipts" in view:
            return encode(dict(decision="accept", summary="已核对回执", follow_up=""))
        if "stage" in view:
            fields = response_format["json_schema"]["schema"]["properties"]
            return encode({**dict.fromkeys(fields), "text": "跟踪使用效果，等待后续反馈。"})
        uid = view["employee"]["id"]
        day, morning = view["clock"]["day"], view["clock"]["minute"] == 540
        project, request, calls = "", "", []
        if uid in ("t1sup-5", "beng-6"):
            assert "harness" not in view["employee"]["projects"]
            assert "harness" not in view["coordination"]["requests"]
            assert not view["employee"]["harness"]["can_publish"]
        if uid == "beng-6" and morning and day in (1, 3):
            project, request = "release", "查询历史账单经验"
            calls = [("retrieve_memory", dict(query=QUERY))]
        if (day, morning, uid) == (1, True, "t1sup-5"):
            project, request = "brief", "查询跨区告警经验，若无匹配则向产品负责人反馈"
            calls = [
                (
                    "retrieve_memory",
                    dict(query="跨区域 告警去重 续约窗口 源地址 跨城链路 补偿规则"),
                ),
                ("send_mail", dict(recipient="engmgr-1", subject="[Harness] 检索体验", body=NOTE)),
            ]
        if (day, morning, uid) == (1, False, "engmgr-1"):
            project, request = "harness", "读反馈并请平台工程师评估和处理检索问题"
            [notice] = view["notifications"]["mail"]
            assert NOTE not in notice and "<colleague.1@internet.test>" in notice
            calls = [
                ("read_mail", dict(message_id="<colleague.1@internet.test>")),
                ("create_work_request", dict(assignee="pleng-3", objective=NOTE, due_day="2")),
            ]
        if (day, morning, uid) == (2, True, "pleng-3"):
            project, request = "harness", "承接请求，核对基版并发布关键词改查，提交变更说明"
            [item] = view["coordination"]["requests"][project]
            assert item["objective"] == NOTE and item["status"] == "requested"
            calls = [
                ("update_work_request", dict(id="1", base="1", action="accept")),
                ("inspect_component", dict(name="Memory")),
                (
                    "publish_component",
                    dict(
                        name="Memory",
                        base="release-1",
                        definition=encode(dict(self.memory, on_miss="keyword")),
                    ),
                ),
                ("write", dict(ref=DOC + "@0", text="已发布授权范围内的关键词改查，待核验效果。")),
                (
                    "update_work_request",
                    dict(id="1", base="2", action="submit", deliverable=DOC + "@1"),
                ),
            ]
        if (day, morning, uid) == (2, False, "engmgr-1"):
            project, request = "harness", "阅读变更说明并验收该请求"
            [item] = view["coordination"]["requests"][project]
            assert item["status"] == "submitted"
            calls = [
                ("read", dict(ref=item["deliverable"])),
                ("update_work_request", dict(id="1", base="3", action="complete")),
            ]
        self.calls = iter(calls)
        return encode(
            dict(
                action="delegate" if calls else "wait",
                project=project,
                request=request,
                reason="按职责处理",
                review=False,
                follow_up=None,
            )
        )


def test_feedback_release_and_cross_project_use_after_restore(tmp_path, monkeypatch):
    origin, first, snap, last = (tmp_path / n for n in ("company", "start", "frozen", "last"))
    company.create_company(origin, company.load_config(company.PRODUCT))
    with closing(open_snapshot(origin / "day0.sqlite3")) as db:
        memory = releases.release(db)["components"]["Memory"]["definition"]
    monkeypatch.setattr(normal, "CompanyModel", lambda _: Staff(memory))
    monkeypatch.setattr(normal, "services", office)
    normal.run(origin, first, days=2, workers=1)
    checkpoint.freeze(first, snap)
    normal.resume(snap, last, days=1)
    report = normal.read_report(last)
    events = report["run"]["events"]
    assert report["options"]["coordination"] == [[1, "review"]]
    assert {e["team"] for e in events if e["status"] == "held"} == {
        "harness",
        "brief",
        "release",
        "continuity",
    }
    actions = [r for e in events if "view" in e for r in e.get("job", {}).get("records", [])]
    missing = [r for r in actions if not r["ok"]]
    assert len(missing) == 2 and {r["employee"] for r in missing} == {"t1sup-5", "beng-6"}
    assert all(r["result"].get("error") == "No matching shared memory" for r in missing)
    sent, opened = [r for r in actions if r["tool"] in ("send_mail", "read_mail")]
    assert sent["employee"] == "t1sup-5" and opened["employee"] == "engmgr-1"
    assert sent["work_id"] == "brief" and opened["work_id"] == "harness"
    assert sent["result"]["message_id"] == opened["result"]["message_id"]
    assert opened["result"]["body"] == NOTE
    changes = [r for r in actions if r["tool"] in ("create_work_request", "update_work_request")]
    assert {r["work_id"] for r in changes} == {"harness"}
    assert [r["result"]["status"] for r in changes] == [
        "requested",
        "accepted",
        "submitted",
        "completed",
    ]
    [published] = [r for r in actions if r["tool"] == "publish_component"]
    assert published["work_id"] == "harness" and published["employee"] == "pleng-3"
    before, after = [
        r for r in actions if r["tool"] == "retrieve_memory" and r["employee"] == "beng-6"
    ]
    assert before["release"] == "release-1" and not before["ok"]
    assert after["release"] == published["result"]["release"] == "release-2"
    assert after["employee"] == "beng-6" and after["work_id"] == "release"
    assert after["result"]["fallback"] == "keyword" and after["result"]["scopes"] == ["release"]
    [branch] = audit(snap, [last])["branches"]
    assert branch["coordination"]["memory_lookups"]["release-2"]["fallback_hits"] == 1
