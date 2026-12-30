"""Prefix comparisons must not turn a later read, decision or grant into earlier evidence."""

from contextlib import closing
import json

import pytest
from test_product_flow import Staff, office

from morpheus.evaluation import shared_work
from morpheus.simulation import company, normal, releases
from morpheus.simulation.snapshot import open_snapshot
from morpheus.simulation.storage import copy_db
from scripts.audit_information import compare, failure, rate, window


class ExchangeStaff(Staff):
    def choose(self, prompt, *, response_format):
        value = super().choose(prompt, response_format=response_format)
        view = json.loads(prompt.splitlines()[-1])
        if "employee" not in view or "receipts" in view or "stage" in view:
            return value
        uid = view["employee"]["id"]
        if view["clock"]["day"] == 1 and view["clock"]["minute"] == 540 and uid == "t1sup-5":
            self.calls = iter(
                [
                    *self.calls,
                    (
                        "ask_information",
                        dict(recipient="harness", kind="feedback", question="历史检索无结果。"),
                    ),
                ]
            )
        if view["clock"]["day"] == 1 and view["clock"]["minute"] != 540 and uid == "engmgr-1":
            self.calls = iter(
                [
                    ("list_information", dict(kind="feedback")),
                    ("read_information", dict(ref="exchange:1@1")),
                    (
                        "reply_information",
                        dict(
                            request="exchange:1@1",
                            decision="unavailable",
                            answer="现有资料不足以核实。",
                        ),
                    ),
                    *self.calls,
                ]
            )
        return value


FILE = "file:personal/engmgr-1:核验副本"
PROJECT = "file:project/harness:核验记录"


class ShareStaff(Staff):
    def choose(self, prompt, *, response_format):
        value = super().choose(prompt, response_format=response_format)
        view = json.loads(prompt.splitlines()[-1])
        if "employee" not in view or "stage" in view or "receipts" in view:
            return value
        when = (view["clock"]["day"], view["clock"]["minute"] == 540, view["employee"]["id"])
        if when == (1, False, "engmgr-1"):
            self.calls = iter(
                [
                    *self.calls,
                    ("write", dict(ref=PROJECT + "@0", text="供同事核实")),
                    ("write", dict(ref=FILE + "@0", text="个人核验副本")),
                    ("share", dict(ref=FILE + "@1", recipient="pleng-3")),
                    ("read", dict(ref=PROJECT + "@1")),
                    ("read", dict(ref=FILE + "@1")),
                ]
            )
        elif when == (2, True, "pleng-3"):
            self.calls = iter(
                [
                    ("read", dict(ref=FILE + "@1")),
                    ("read", dict(ref=FILE + "@1")),
                    ("read", dict(ref=PROJECT + "@1")),
                    *self.calls,
                ]
            )
        return value


def simulate(tmp_path, monkeypatch, name, days, *, flow=False, staff=Staff):
    cfg = company.load_config(company.PRODUCT)
    if flow:
        cfg["operations"]["information_flow"] = True
    origin, run = tmp_path / (name + "-origin"), tmp_path / name
    company.create_company(origin, cfg)
    with closing(open_snapshot(origin / "day0.sqlite3")) as db:
        memory = releases.release(db)["components"]["Memory"]["definition"]
    monkeypatch.setattr(
        normal, "CompanyModel", lambda _: (ExchangeStaff if flow else staff)(memory)
    )
    monkeypatch.setattr(normal, "services", office)
    normal.run(origin, run, days=days, workers=1)
    return run


def test_prefix_counts_only_peer_and_recipient_body_reads(tmp_path, monkeypatch):
    base = simulate(tmp_path, monkeypatch, "base", 2, staff=ShareStaff)
    with pytest.raises(ValueError, match="information_flow"):
        compare(base, base)
    report = normal.read_report(base)
    with closing(open_snapshot(base / "final.sqlite3")) as final, closing(copy_db(final)) as db:
        first = window(db, report, 1)["shared_work"]
        assert first["direct_shares"] == 1 and first["project_versions"] == 1
        assert not first["recipient_reads"] and not first["peer_read_versions"]
        both = window(db, report, 2)["shared_work"]
        assert both["recipient_reads"] == 1 and both["peer_read_versions"] == both["project_versions"] == 2
        assert not shared_work(db, report["run"]["events"], after=1)["direct_shares"]
        db.execute(
            "UPDATE source_event SET citation=citation||'0' WHERE kind='channel' AND uid='pleng-3' AND citation=?",
            (FILE + "@1",),
        )
        assert not window(db, report, 2)["shared_work"]["recipient_reads"]


def test_paired_replay_rejects_unmatched_windows(tmp_path, monkeypatch):
    base = simulate(tmp_path, monkeypatch, "base", 2)
    flow = simulate(tmp_path, monkeypatch, "flow", 1, flow=True)
    with pytest.raises(ValueError, match="common"):
        compare(base, flow)
    with pytest.raises(ValueError, match="incompatible"):
        compare(base, flow, days=2)
    result = compare(base, flow, days=1)
    assert (
        result["test_double"]
        and result["baseline"]["shared_work"] == result["information"]["shared_work"]
    )
    assert result["information"]["information_body_contacts"] == {"feedback": 1}
    assert result["information"]["exchanges"] == dict(
        requests_and_feedback=1,
        decisions={"unavailable": 1},
        recipient_read_exact_version=rate(1, 2),
        question_or_feedback_read=rate(1, 1),
        answer_read=rate(0, 1),
    )


def test_denial_is_not_inferred_from_a_missing_message():
    assert failure(None, {"result": {"error": "No read access"}}, 1, 1) == "permission_denied"
    unverified = {"result": {"error": "No verified message in this mailbox"}}
    assert failure(None, unverified, 1, 1) == "other_or_uncertain"
