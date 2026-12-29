"""Model turns overlap. Service calls, even from distinct sessions, stay on their owner."""

from contextlib import contextmanager
import json
from threading import Barrier, Event, get_ident
from types import SimpleNamespace

import pytest
from illustrated_agents import Response
from helpers import company_db
from morpheus.simulation.collaboration import Collaboration
from morpheus.simulation.correspondence import Correspondence
from morpheus.simulation.metrics import model_request_id
from morpheus.simulation.recording import Tape
from scripts.audit_smoke import check_visibility
from morpheus.simulation.runtime import Office
from morpheus.simulation.storage import encode
from morpheus.simulation.workspace import Workspace


@contextmanager
def office(root, model=None, tape=None):
    with company_db() as db:
        files, collab = Workspace(db, root), Collaboration(db)
        services = SimpleNamespace(
            files=files, collab=collab, mail=Correspondence(db, None), extensions=(files, collab)
        )
        yield Office(db, services, tape or Tape(), model)


def decision(team="", request=""):
    return encode(
        dict(
            action="delegate" if team else "wait", project=team, request=request, reason="岗位工作"
        )
    )


def reply(tool, **args):
    return Response(
        tool_call={
            "id": f"action{model_request_id.get()}",
            "type": "function",
            "function": dict(name=tool, arguments=encode(args)),
        }
    )


class Overlap:
    def __init__(self):
        self.sync = Barrier(2, timeout=4)
        self.entered = {}
        self.done = Event()

    def choose(self, prompt):
        frame = json.loads(prompt.splitlines()[-1])
        uid = frame["employee"]["id"]
        idx = model_request_id.get()
        self.entered[idx] = (uid, get_ident())
        self.sync.wait()
        if idx == 1:
            assert self.done.wait(4)
        return decision()


def test_concurrent_round_replays_actual_completion_order(tmp_path):
    model = Overlap()
    roster = ["beng-6", "engmgr-1"]
    with office(tmp_path / "live", model) as sim:
        events = sim.run(1, 1, roster, workers=2, observer=lambda event: model.done.set())
        assert [row["uid"] for row in events] == [model.entered[i][0] for i in (2, 1)]
        assert len(set(i for _, i in model.entered.values())) == 2
        assert all(i != get_ident() for _, i in model.entered.values())
        log = sim.tape.entries
        assert [r["actor"] for r in log] == ["D1-R1-" + e["uid"] for e in events]
        assert [r["request_id"] for r in log] == [2, 1]
    with office(tmp_path / "replay", tape=Tape(log)) as sim:
        assert sim.run(1, 1, roster, workers=2) == events
        assert sim.tape.position == len(log)
    for field in ["actor", "input", "request_id"]:
        altered = [dict(row) for row in log]
        altered[0][field] = "bad"
        with office(tmp_path / field, tape=Tape(altered)) as sim:
            with pytest.raises(LookupError):
                sim.run(1, 1, roster, workers=2)


def test_no_duplicate_activation_or_work_across_round_barrier(tmp_path):
    class Engine:
        def choose(self, prompt):
            return decision()

    with office(tmp_path, Engine()) as sim:
        events = sim.run(3, 2, list(sim.staff), workers=3)
        assert len(events) == 48
        assert [(e["day"], e["round"]) for e in events] == [
            (day, r) for day in range(1, 4) for r in (1, 2) for _ in range(8)
        ]
        assert len({(e["day"], e["round"], e["uid"]) for e in events}) == 48
        assert len(sim.tape.timings["employees"]) == 48
        assert len(sim.tape.timings["model"]) == 48
        assert {r["request_id"] for r in sim.tape.timings["model"]} == set(range(1, 49))
        assert all(s["queued"] <= s["start"] <= s["end"] for s in sim.tape.timings["model"])


def ok_review():
    return encode(dict(decision="accept", summary="已核对", follow_up=""))


def actor_id(messages):
    request = next(m["content"] for m in messages if m["role"] == "user")
    return json.loads(request[request.index("{") :].split("\n员工委托")[0])["员工编号"]


def test_same_round_visibility_and_conflicting_commit_before_writer_has_finished(tmp_path):
    """The first writer is still waiting for its model when a second employee reads."""

    class Race:
        written = Event()
        read = Event()
        started = Barrier(2, timeout=4)

        def choose(self, prompt):
            if "receipts" in json.loads(prompt.splitlines()[-1]):
                return ok_review()
            return decision("release", "检查项目状态")

        def generate(self, messages, tools=None, **kwargs):
            actor = actor_id(messages)
            turns = sum(m["role"] == "tool" for m in messages)
            target = "file:project/release:summary.md@"
            if turns == 0:
                self.started.wait()
                if actor == "engmgr-1":
                    assert self.written.wait(4)
                    return reply("read", ref=target + "latest")
                return reply("write", ref=target + "0", text="初稿")
            if actor == "beng-6":
                self.written.set()
                assert self.read.wait(4)
            elif turns == 1:
                assert "初稿" in messages[-1]["content"]
                return reply("write", ref=target + "0", text="冲突")
            else:
                self.read.set()
            return Response(content="完成")

    roster = ["beng-6", "engmgr-1"]
    with office(tmp_path / "first", Race()) as sim:
        events = sim.run(1, 1, roster, workers=2)
        assert [e["view_seq"] for e in events] == [0, 0]
        assert list(
            sim.db.execute("SELECT employee,tool,outcome FROM service_action ORDER BY seq")
        ) == [
            ("beng-6", "write_workspace", "write"),
            ("engmgr-1", "read_workspace", "read"),
            ("engmgr-1", "write_workspace", "failed"),
        ]
        assert sim.db.execute("SELECT count(*) FROM workspace_file").fetchone() == (1,)
        assert check_visibility(sim.db, events)["views"] == 2
        log = sim.tape.entries
    with office(tmp_path / "replay", tape=Tape(log)) as sim:
        assert sim.run(1, 1, roster, workers=2) == events
        assert sim.tape.position == len(log)


def test_publication_does_not_change_inflight_pin_and_later_delegation_gets_new_release(tmp_path):
    class Publish:
        old_pin = Event()
        published = Event()

        def choose(self, prompt):
            frame = json.loads(prompt.splitlines()[-1])
            if "receipts" in frame:
                return ok_review()
            if frame["employee"]["id"] == "engmgr-1":
                assert self.published.wait(4)
            return decision("release", "核对经验")

        def generate(self, messages, tools=None, **kwargs):
            actor = actor_id(messages)
            if not any(m["role"] == "tool" for m in messages):
                if actor == "pleng-3":
                    assert self.old_pin.wait(4)
                    return reply(
                        "publish_component",
                        name="Memory",
                        base="release-1",
                        definition=encode({"entries": ["账期交接示例说明"]}),
                    )
                if actor == "beng-6":
                    self.old_pin.set()
                    assert self.published.wait(4)
                return reply("retrieve_memory", query="账期交接示例说明")
            if actor == "pleng-3":
                self.published.set()
            return Response(content="已核验")

    roster = ["beng-6", "engmgr-1", "pleng-3"]
    with office(tmp_path / "first", Publish()) as sim:
        events = sim.run(1, 1, roster, workers=3)
        jobs = {e["uid"]: e["job"] for e in events}
        assert jobs["beng-6"]["release"] == "release-1"
        assert jobs["engmgr-1"]["release"] == "release-2"
        assert "账期交接示例说明" not in str(jobs["beng-6"]["records"][0]["result"])
        assert "账期交接示例说明" in str(jobs["engmgr-1"]["records"][0]["result"])
        log = sim.tape.entries
    with office(tmp_path / "replay", tape=Tape(log)) as sim:
        assert sim.run(1, 1, roster, workers=3) == events


def test_real_services_keep_employee_identity_when_model_replies_overlap(tmp_path, monkeypatch):
    """Use local mail, browser, repository, chat and calendar with only the LLM replaced."""
    from morpheus.simulation import company, normal, development, greenmail
    from scripts.audit_smoke import audit

    if not greenmail.DEFAULT_JAR.exists() or not development.DEFAULT_BINARY.exists():
        pytest.skip("local enterprise service binaries not installed")

    sync = Barrier(8, timeout=10)
    calls = {
        "beng-6": ("read_code", dict(ref="main")),
        "engmgr-1": (
            "book_meeting",
            dict(team="release", day="2", minute="660", duration="30", topic="评审"),
        ),
        "pleng-3": ("write", dict(ref="file:project/release:scope.md@0", text="范围")),
        "supops-1": ("send_mail", dict(recipient="sre-3", subject="请核实", body="核实范围。")),
        "sre-3": ("browse_page", dict(page="status")),
        "rellead-1": ("retrieve_memory", dict(query="客户反馈")),
        "incmd-1": ("post_message", dict(destination="continuity", text="今日复核")),
        "t1sup-5": ("search", dict(query="R000000005@1")),
    }

    def generate(self, messages, tools=None, **kwargs):
        if not tools:
            frame = json.loads(messages[-1]["content"].splitlines()[-1])
            if "receipts" in frame:
                return Response(content=ok_review())
            sync.wait()
            if frame["clock"]["minute"] != 540:
                return Response(content=decision())
            return Response(
                content=decision(next(iter(frame["employee"]["projects"])), "核实本次工作")
            )
        if any(m["role"] == "tool" for m in messages):
            return Response(content="已处理。")
        name, args = calls[actor_id(messages)]
        return reply(name, **args)

    monkeypatch.setattr("morpheus.simulation.assistant.DeepSeekModel.generate", generate)
    src, out = tmp_path / "company", tmp_path / "live"
    company.create_company(src, company.load_config())
    verified = normal.run(src, out, days=1, rounds=2, workers=8)
    assert verified["metrics"]["confirmed"] == 8
    assert verified["services"]["confirmed_writes"] == 4
    assert normal.verify(out) == verified
    report = audit(out, src, 1)
    assert report["timing"]["model_peak_concurrency"] == 8
    assert report["timing"]["tools"]["count"] == 8
    assert report["timing"]["transport"]["attempts"] == 0
    assert report["model"]["completed"] == report["model"]["requests"]
    assert report["users"] == 8


def test_new_message_can_be_read_mid_delegation_without_injecting_body(tmp_path):
    class Mail:
        started = Event()
        sent = Event()
        read = Event()

        def choose(self, prompt):
            if "receipts" in json.loads(prompt.splitlines()[-1]):
                return ok_review()
            return decision("release", "跟进小组讨论")

        def generate(self, messages, tools=None, **kwargs):
            actor = actor_id(messages)
            turns = sum(m["role"] == "tool" for m in messages)
            if actor == "beng-6":
                if not turns:
                    assert self.started.wait(3)
                    return reply("post_message", destination="engmgr-1", text="只在读信时可见")
                self.sent.set()
                assert self.read.wait(3)
            elif turns == 0:
                self.started.set()
                assert self.sent.wait(3)
                return reply("load_skill")
            elif turns == 1:
                assert "新增的未读通知" in messages[-1]["content"]
                assert "只在读信时可见" not in str(messages)
                return reply("read_messages")
            else:
                assert "只在读信时可见" in messages[-1]["content"]
                self.read.set()
            return Response(content="已处理")

    roster = ["beng-6", "engmgr-1"]
    with office(tmp_path / "live", Mail()) as sim:
        events = sim.run(1, 1, roster, workers=2)
        assert sim.db.execute("SELECT uid,citation FROM channel_contact").fetchall() == [
            ("engmgr-1", "chat:1")
        ]
        log = sim.tape.entries
    with office(tmp_path / "replay", tape=Tape(log)) as sim:
        assert sim.run(1, 1, roster, workers=2) == events


def test_unconfirmed_write_is_recorded_once_and_other_sessions_continue(tmp_path):
    from morpheus.simulation.services import ServiceCalls

    class Matrix:
        attempts = 0

        def post(self, *args):
            self.attempts += 1
            raise TimeoutError("sensitive wire metadata")

    class Engine:
        def choose(self, prompt):
            if "receipts" in json.loads(prompt.splitlines()[-1]):
                return ok_review()
            return decision("release", "通知团队")

        def generate(self, messages, tools=None, **kwargs):
            if actor_id(messages) == "beng-6":
                return reply("post_message", destination="release", text="更新")
            return Response(content="先核实")

    server = Matrix()
    roster = ["beng-6", "engmgr-1"]
    with office(tmp_path / "first", Engine()) as sim:
        sim.svc.collab.matrix = ServiceCalls(sim.tape, "Matrix", server)
        events = sim.run(1, 1, roster, workers=2)
        assert server.attempts == 1
        assert {e["status"] for e in events} == {"returned", "assistant_error"}
        assert sim.db.execute("SELECT tool,outcome FROM service_action").fetchall() == [
            ("post_message", "failed")
        ]
        assert not sim.db.execute("SELECT 1 FROM chat").fetchone()
        assert len(sim.tape.timings["tools"]) == 1
        log = sim.tape.entries
        assert "sensitive wire" not in str(log)
    with office(tmp_path / "replay", tape=Tape(log)) as sim:
        sim.svc.collab.matrix = ServiceCalls(sim.tape, "Matrix", None)
        assert sim.run(1, 1, roster, workers=2) == events
