"""Branch a real local office with a scripted employee model and replay its handoff."""

from contextlib import closing
import json

import pytest

from helpers import ToolTurns
from morpheus.simulation import checkpoint, company, development, greenmail, normal, requests
from morpheus.simulation.snapshot import open_snapshot
from morpheus.simulation.storage import encode
from scripts.audit_branches import audit


TEAM = ["beng-6", "engmgr-1", "pleng-3"]
MINUTES = "doc:release:例会纪要-D3@1"
SUMMARY = "建议复核交接范围，尚未确认承接人。"
PRODUCT = "doc:release:交接复核@1"


class Probe(ToolTurns):
    def __init__(self):
        super().__init__([])
        self.stages = []

    def usage(self):
        return {"test_double": True}

    def choose(self, prompt, *, response_format):
        view = json.loads(prompt.splitlines()[-1])
        if "receipts" in view:
            return encode(dict(decision="accept", summary="已核对", follow_up=""))
        uid = view["employee"]["id"]
        if stage := view.get("stage"):
            assert view["day"] == 3 and view["team"] == "release"
            assert len(view["discussion"]) == {"prepare": 0, "reply": 3, "minutes": 6}[stage]
            self.stages.append((stage, uid))
            return encode(dict(text=SUMMARY if stage == "minutes" else f"{uid} 提议核对交接范围"))
        day, minute = view["clock"]["day"], view["clock"]["minute"]
        coordination = view.get("coordination", {})
        calls = []
        if day == 3 and minute > 540 and uid == "engmgr-1" and coordination.get("minutes"):
            assert coordination["minutes"]["release"] == MINUTES
            assert not coordination["requests"]
            request = dict(assignee="beng-6", objective="复核交接范围", reference=MINUTES)
            calls = [("create_work_request", request)]
        if day == 4 and minute == 540 and uid == "beng-6":
            [item] = coordination["requests"]["release"]
            assert item["status"] == "requested" and item["reference"] == MINUTES
            calls = [
                ("list_calendar", dict(day="3")),
                ("read", dict(ref=MINUTES)),
                ("update_work_request", dict(id="1", base="1", action="accept")),
                ("write", dict(ref="doc:release:交接复核@0", text="已核查全部交接项")),
                (
                    "update_work_request",
                    dict(id="1", base="2", action="submit", deliverable=PRODUCT),
                ),
            ]
        if day == 4 and minute > 540 and uid == "engmgr-1":
            [item] = coordination["requests"]["release"]
            assert item["status"] == "submitted" and item["deliverable"] == PRODUCT
            calls = [
                ("read", dict(ref=PRODUCT)),
                ("update_work_request", dict(id="1", base="3", action="complete")),
            ]
        self.calls = iter(calls)
        return encode(
            dict(
                action="delegate" if calls else "wait",
                review=False,
                follow_up=None,
                project="release",
                request="核对交接" if calls else "",
                reason="按职责核验",
            )
        )


@pytest.mark.skipif(
    not (greenmail.DEFAULT_JAR.exists() and development.DEFAULT_BINARY.exists()),
    reason="requires local enterprise services",
)
def test_meeting_branch_and_cross_day_handoff(tmp_path, monkeypatch):
    probe = Probe()
    monkeypatch.setattr(normal, "CompanyModel", lambda name: probe)
    origin, base, frozen, off, branch, second, child = (
        tmp_path / n for n in ["company", "run", "day2", "off", "business", "day3", "day4"]
    )
    company.create_company(origin, company.load_config(company.ENTERPRISE))
    normal.run(origin, base, days=2, rounds=2, roster=TEAM, workers=1, coordination="off")
    first = checkpoint.freeze(base, frozen)
    normal.resume(frozen, off, days=1)
    assert not probe.stages
    assert normal.read_report(off)["options"]["coordination"] == [[1, "off"]]
    with closing(open_snapshot(off / "final.sqlite3")) as db:
        assert not db.execute("SELECT 1 FROM meeting").fetchone()

    normal.resume(frozen, branch, days=1, coordination="business")
    control, treatment = audit(frozen, [off, branch])["branches"]
    assert control["opportunities"] == treatment["opportunities"] == 6
    assert control["coordination"]["model_calls"] == 0
    assert treatment["coordination"]["model_calls"] == 7
    assert treatment["writes"] == {"create_work_request": 1}
    stages = list(probe.stages)
    assert stages == [(stage, uid) for stage in ("prepare", "reply") for uid in TEAM] + [
        ("minutes", "engmgr-1")
    ]
    third = checkpoint.freeze(branch, second)
    objects = third["boundary"]["objects"]
    assert objects["meeting"] == objects["shared_doc"] == 1
    with closing(open_snapshot(second / "final.sqlite3")) as db:
        assert requests.summary(db)["transitions"] == {"requested": 1}
        links = dict(db.execute("SELECT kind,remote_id FROM service_event"))

    normal.resume(second, child, days=1)
    report = normal.read_report(child)
    assert report["options"]["coordination"] == [[1, "off"], [3, "business"]]
    assert probe.stages == stages
    events = report["run"]["events"]
    [session] = [e for e in events if e.get("kind") == "meeting"]
    assert session["status"] == "held" and session["minutes_ref"] == MINUTES
    [job] = [e["job"] for e in events if e["day"] == 4 and e["round"] == 1 and e["uid"] == "beng-6"]
    calendar, document = (row["result"] for row in job["records"][:2])
    [meeting] = calendar["meetings"]
    assert meeting["team"] == "release" and meeting["event_id"] == links["meeting"]
    assert SUMMARY in document["body"] and document["event_id"] == links["doc"]
    with closing(open_snapshot(child / "final.sqlite3")) as db:
        counts = requests.summary(db)
        assert (
            counts["created"] == counts["linked"] == counts["cross_day"] == counts["completed"] == 1
        )
        assert counts["pending_end"] == 0
    assert normal.verify(child)["history"] == [first["boundary"], third["boundary"]]
    [handoff] = audit(second, [child])["branches"]
    observations = handoff["coordination"]["outcomes"]
    assert (
        observations["minutes_reader_versions"]
        == observations["prior_minutes_reader_versions"]
        == 1
    )
    assert observations["submitted_versions"] == observations["completed_versions"] == 1
    assert not observations["published_components"]
    assert handoff["carryover"]["prior_peer_channel_contacts"] == {"document": 1}
    assert checkpoint.verify(frozen) == first and checkpoint.verify(second) == third
