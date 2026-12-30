"""A held review can offer a choice. A later lookup exercises the published version."""

from contextlib import closing
from copy import deepcopy
import json

import pytest
from helpers import ToolTurns
from test_continuous_resume import restored
from test_memory_policy import QUERY
from morpheus.simulation import checkpoint, company, normal, releases
from morpheus.simulation.snapshot import open_snapshot
from morpheus.simulation.storage import encode
from scripts.audit_branches import audit
from scripts.audit_continuous import check, memory_outcomes


class Choices(ToolTurns):
    def __init__(self, definition, publish):
        super().__init__([])
        self.definition = definition
        self.publish = publish
        self.offers = []

    def usage(self):
        return {"test_double": True}

    def choose(self, prompt, *, response_format):
        frame = json.loads(prompt.splitlines()[-1])
        if "receipts" in frame:
            return encode(dict(decision="accept", summary="确认记录", follow_up=""))
        uid = frame["employee"]["id"]
        if "stage" in frame:
            fields = response_format["json_schema"]["schema"]["properties"]
            result = dict(text="继续核实")
            if "proposal" in fields:
                result["proposal"] = dict(
                    component="Memory",
                    basis=frame["employee"]["recent"][0]["id"],
                    problem="长查询无匹配时无法缩小范围",
                    change="为无匹配情况增加关键词改查",
                )
            if "opinion" in fields:
                result["opinion"] = None
            return encode(result)
        day, minute = frame["clock"]["day"], frame["clock"]["minute"]
        window = frame["coordination"].get("maintenance_window")
        calls = []
        if uid == "beng-6" and day in (1, 4) and minute == 540:
            calls = [("retrieve_memory", dict(query=QUERY))]
        if window:
            assert "可选维护时段" in prompt
            assert "on_miss" in window["release"]["editable"]["Memory"]
            self.offers.append((day, uid, window["release"]["ids"]))
            if self.publish:
                calls = [
                    ("inspect_component", dict(name="Memory")),
                    (
                        "publish_component",
                        dict(
                            name="Memory",
                            base="release-1",
                            definition=encode(dict(self.definition, on_miss="keyword")),
                        ),
                    ),
                    (
                        "review_improvement",
                        dict(
                            id="1",
                            base="1",
                            decision="published",
                            reason="空结果时在原授权范围内改查",
                            release="release-2",
                        ),
                    ),
                ]
        self.calls = iter(calls)
        return encode(
            dict(
                action="delegate" if calls else "wait",
                project="release" if calls else "",
                request=("检索经验" if uid == "beng-6" else "核实并发布无匹配改查设置，登记建议")
                if calls
                else "",
                reason="按职责安排",
                review=False,
                follow_up=None,
            )
        )


@pytest.mark.parametrize("publish", [False, True])
def test_post_meeting_choice_and_next_employee_receipt(tmp_path, monkeypatch, publish):
    origin, first, snap, last = (tmp_path / n for n in ("company", "start", "frozen", "last"))
    company.create_company(origin, company.load_config(company.ENTERPRISE))
    with closing(open_snapshot(origin / "day0.sqlite3")) as db:
        definition = releases.release(db)["components"]["Memory"]["definition"]
    model = Choices(definition, publish)
    monkeypatch.setattr(normal, "CompanyModel", lambda _: model)
    monkeypatch.setattr(normal, "services", restored)
    normal.run(
        origin, first, days=3, workers=1, roster=["pleng-3", "engmgr-1", "beng-6"], continuous=True
    )
    assert model.offers == [(3, "pleng-3", [1])]
    before = normal.read_report(first)
    initial = next(e["job"] for e in before["run"]["events"] if e["uid"] == "beng-6" and "job" in e)
    assert not initial["records"][0]["ok"]
    with closing(open_snapshot(first / "final.sqlite3")) as db:
        facts = check(db, before)
        assert facts["maintenance_windows"] == 1
        assert facts["decisions"] == ({"published": 1} if publish else {})
        assert facts["pending_end"] == int(not publish)
        bad = deepcopy(before)
        e = next(e for e in bad["run"]["events"] if "view" in e and e["uid"] == "beng-6")
        e["view"]["coordination"]["maintenance_window"] = {"release": {"ids": [1]}}
        with pytest.raises(ValueError, match="maintenance window"):
            check(db, bad)
    checkpoint.freeze(first, snap)
    normal.resume(snap, last, days=1)
    branch = audit(snap, [last])["branches"][0]
    assert branch["support_from"] == 1
    assert (
        branch["opportunities"] == 6
        and branch["coordination"]["improvements"]["maintenance_windows"] == 0
    )
    log = normal.read_report(last)
    (peer,) = [e["job"] for e in log["run"]["events"] if e["day"] == 4 and "job" in e]
    assert peer["employee"] == "beng-6"
    assert peer["release"] == ("release-2" if publish else "release-1")
    assert peer["records"][0]["ok"] is publish
    assert (peer["records"][0]["result"].get("fallback") == "keyword") is publish
    lookups = branch["coordination"]["memory_lookups"][peer["release"]]
    assert lookups["calls"] == 1 and lookups["fallback_hits"] == int(publish)
    assert lookups["misses"] == int(not publish)
    if publish:
        peer["records"][0]["result"]["scopes"] = ["continuity"]
        with closing(open_snapshot(last / "final.sqlite3")) as db:
            with pytest.raises(ValueError, match="cross-project fallback"):
                memory_outcomes(db, log["run"]["events"], 3)
