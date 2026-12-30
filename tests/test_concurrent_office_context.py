"""A slow employee decision and its later delegation can observe different receipts."""

from contextlib import closing
import json
import sqlite3
from threading import Event
from types import SimpleNamespace

import pytest
from illustrated_agents import Response
from test_scheduler import actor_id, ok_review, reply

from morpheus.simulation import company
from morpheus.simulation.collaboration import Collaboration
from morpheus.simulation.correspondence import Correspondence
from morpheus.simulation.recording import Tape
from morpheus.simulation.runtime import Office
from morpheus.simulation.storage import encode


class DelayedDecision:
    def __init__(self):
        self.committed = Event()

    def choose(self, prompt, *, response_format):
        frame = json.loads(prompt.splitlines()[-1])
        if "receipts" in frame:
            return ok_review()
        work = frame["clock"]["minute"] == 540
        if work and frame["employee"]["id"] == "incmd-1":
            assert self.committed.wait(5)
        return encode(
            dict(
                action="delegate" if work else "wait",
                project="continuity" if work else "",
                request="核查申请与工单" if work else "",
                reason="按职责",
                review=False,
                follow_up=None,
            )
        )

    def generate(self, messages, tools=None, **kwargs):
        calls = sum(m["role"] == "tool" for m in messages)
        if actor_id(messages) == "sre-3":
            if calls == 0:
                return reply("request_record", key="ingress-log")
            if calls == 1:
                return reply(
                    "create_work_request", assignee="incmd-1", objective="核对新增订单资料"
                )
            self.committed.set()
        elif calls == 0:
            prompt = next(m["content"] for m in messages if m["role"] == "user")
            profile = json.loads(prompt[prompt.index("{") :].split("\n员工委托")[0])
            self.catalog = profile["项目可调取档案（仅目录，回执不含正文）"]
            self.observed = json.loads(profile["本人当前可见通知"][-1])
            return reply("list_work_requests")
        return Response(content="已核对")


def run(tape, fresh, model=None):
    with closing(sqlite3.connect(":memory:")) as db:
        company.generate(db, company.load_config(company.ENTERPRISE))
        collab = Collaboration(db)
        services = SimpleNamespace(
            collab=collab, mail=Correspondence(db, None), extensions=(collab,)
        )
        return Office(db, services, tape, model).run(
            1,
            2,
            ["incmd-1", "sre-3"],
            workers=2,
            coordination=[[1, "review"]],
            enterprise_from=1,
            **({"fresh_context_from": 1} if fresh else {}),
        )


@pytest.mark.parametrize("fresh", [False, True])
def test_delegation_refreshes_same_round_receipts_without_changing_initial_view(fresh):
    tape, engine = Tape(), DelayedDecision()
    events = run(tape, fresh, engine)
    first, second = [e for e in events if e["uid"] == "incmd-1"]
    before = first["view"]["coordination"]
    assert before["archives"]["ingress-log"]["status"] == "available"
    assert not before["requests"]
    assert engine.catalog["ingress-log"]["status"] == "pending"
    [current] = first["job"]["records"][0]["result"]["requests"]
    if fresh:
        assert engine.observed["archives"]["ingress-log"]["status"] == "pending"
        [created] = engine.observed["requests"]
        assert current["id"] == created["id"] and created["assignee"] == "incmd-1"
    else:
        # Preserve the original input for exact replay of the first 6.7 tapes.
        assert engine.observed["archives"]["ingress-log"]["status"] == "available"
        assert not engine.observed["requests"]
    assert second["view"]["coordination"]["archives"]["ingress-log"]["status"] == "delivered"
    assert run(Tape(tape.entries), fresh) == events
