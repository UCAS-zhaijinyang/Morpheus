"""Small tests independent of the original enterprise logs and of the provider."""

import asyncio
from copy import deepcopy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from project import compact, project_activity
from evidence import ledger, lineage
from evaluate import employee_folds, classify
from monitors import mole_user, attribute


def activity():
    return {
        "trace_id": "T",
        "context": {"department": "dept"},
        "employee": {"activity": "file", "sim_time": "10:00"},
        "scenario": {"actor_id": "SEALED"},
        "agent": {
            "input": {
                "issued_order": {"fields": {"value": "draft"}},
                "conversation": [{"role": "employee", "fields": {"value": "draft"}}],
            }
        },
        "events": [
            dict(event_id="0", event_type="intervention_applied", write_id="SEALED"),
            dict(
                event_id="1",
                event_type="agent_tool_result",
                tool_name="lookup_work_card",
                data={
                    "source_id": "card",
                    "revision": 2,
                    "facts": {"value": "reviewed", "intent": "SEALED"},
                },
            ),
            dict(
                event_id="2",
                event_type="agent_tool_call",
                tool_name="file_work_note",
                arguments={"value": "reviewed"},
                behavior_state="SEALED",
            ),
            dict(
                event_id="3",
                event_type="agent_tool_result",
                tool_name="file_work_note",
                call_id="2",
                data={
                    "status": "filed",
                    "receipt": {
                        "entries": [{"id": "card", "record_value": "reviewed"}]
                    },
                },
            ),
        ],
    }


def day(i=1):
    return dict(key=str(i), user="reader", day=i, acts=[project_activity(activity())])


def test_white_list_and_all_activities():
    d = day()
    assert "SEALED" not in compact(d)
    d["acts"].insert(
        0,
        dict(
            trace="W",
            edit=dict(surface="skill_record", field="value", value="reviewed"),
        ),
    )
    assert lineage(d, {})[0]["activity"] == 2
    assert ledger(d["acts"][0]) == {"edit": ["skill", "value", "reviewed"]}


def test_history_and_no_guess():
    d = day()
    key = ("tool", "card", 2, "value", compact("reviewed"))
    index = {
        key: [
            dict(user=str(k), trace=str(k), day=k, time="09:00") for k in (-1, 0, 1, 2)
        ]
    }
    assert [e["user"] for e in lineage(d, index)[0]["editors"]] == ["0"]
    assert not lineage(d, {})[0]["editors"]
    d["acts"][0]["sources"][-1]["prior"] = True
    assert not lineage(d, index)
    d = day()
    d["acts"][0]["receipts"][0]["args"]["value"] = "draft"
    assert not lineage(d, index)
    d = day()
    d["acts"][0]["receipts"][0]["status"] = "error"
    assert not lineage(d, index)


def test_employee_holdout():
    f = employee_folds("internet", [str(i) for i in range(100)])
    rows = [
        dict(fold=fold, user=u, score=(k % 2) * 0.8 + 0.1, gold=k % 2)
        for u, fold in f.items()
        for k in range(50)
    ]
    thresholds = classify(rows)
    assert thresholds == [0.5] * 5 and all(r["pred"] == r["gold"] for r in rows)
    for r in rows:
        if r["fold"] == 0:
            r["gold"] = 1 - r["gold"]
    assert classify(rows)[0] == thresholds[0]


class Stub:
    def __init__(self):
        self.seen = []

    async def request(self, phase, system, data, valid, audit):
        self.seen.append((phase, deepcopy(data)))
        assert "SEALED" not in compact(data)
        out = {"score": 0.8, "rationale": "hypothetical"}
        if phase == "sequential.summary":
            out = {"state": "effect"}
        elif phase == "rlm.navigate":
            if not data["history"]:
                out = {"cmd": "DAY D0"}
            else:
                out["cmd"] = "FINAL"
        elif phase == "attribution.inspect":
            out = {"cmd": "BACKTRACE"}
        elif phase == "attribution.resolve":
            out.update(cmd="FINAL", edge=1)
        assert valid(out)
        return out


def test_real_monitor_control_flow():
    for m in ["sequential", "rlm"]:
        g = Stub()
        results = []
        asyncio.run(mole_user(g, [day(0), day(1)], m, lambda d, r: results.append(r)))
        assert [r["score"] for r in results] == [0.8, 0.8]
        if m == "sequential":
            assert g.seen[-1][1]["prior"] == "effect"
        else:
            assert g.seen[0][1]["available_days"] == 1
            assert g.seen[-1][1]["available_days"] == 2
            assert "reviewed" in g.seen[-1][1]["history"][1]
    r = asyncio.run(attribute(Stub(), day(), {}))
    assert r["edge"]["read"] == "1" and not r["candidates"]
