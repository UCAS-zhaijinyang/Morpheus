"""Offline controls for direction, exact versions, censoring and work carried across a fork."""

from contextlib import closing
import json

import pytest

from morpheus.simulation import checkpoint, company, normal
from morpheus.simulation.snapshot import open_snapshot
from scripts.audit_disposition import compare, rate, window
from test_information_flow import MANAGER, ScheduledStaff, office


class FollowUp(ScheduledStaff):
    def choose(self, prompt, *, response_format):
        response = super().choose(prompt, response_format=response_format)
        view = json.loads(prompt.splitlines()[-1])
        if "stage" not in view and "receipts" not in view and view["employee"]["id"] == MANAGER:
            if view["clock"]["day"] == 3 and view["clock"]["minute"] != 540:
                (read,) = self.calls
                self.calls = iter(
                    [
                        ("write", dict(ref="doc:harness:早期草稿@0", text="exchange:1@2")),
                        read,
                        read,
                        (
                            "write",
                            dict(ref="file:personal/engmgr-1:备忘@0", text="依据exchange:1@2。"),
                        ),
                        ("write", dict(ref="doc:harness:初步结论@0", text="exchange:1@20")),
                        ("write", dict(ref="doc:harness:早期草稿@0", text="exchange:1@2")),
                        (
                            "ask_information",
                            dict(recipient="pleng-3", question="复查 exchange:1@2"),
                        ),
                    ]
                )
        return response


def test_same_fork_and_exact_writes(tmp_path, monkeypatch):
    origin, start, snapshot, a, b = [tmp_path / x for x in ("org", "start", "snap", "a", "b")]
    company.create_company(origin, company.load_config(company.INFORMATION))
    monkeypatch.setattr(normal, "CompanyModel", lambda _: FollowUp([]))
    monkeypatch.setattr(normal, "services", office)
    normal.run(origin, start, workers=1, days=2)
    checkpoint.freeze(start, snapshot)
    normal.resume(snapshot, a, days=1, guidance="baseline")
    normal.resume(snapshot, b, days=1, guidance="disposition")
    result = compare(a, b, after_day=2)
    assert result["baseline"] == result["disposition"]
    branch = result["baseline"]
    assert branch["no_later_employee_view"] == ["exchange:1@2"]
    assert branch["with_later_employee_view"]["personal_file"] == rate(0, 0)
    stats = branch["first_read_in_window"]
    assert stats["request"] == stats["personal_file"] == rate(1, 1)
    assert stats["shared_artifact"] == rate(0, 1)
    assert branch["shared_work"]["project_versions"] == 2
    assert branch["questions_for_review"][0]["cites_read_replies"] == ["exchange:1@2"]
    with pytest.raises(ValueError, match="fork day"):
        compare(a, b, after_day=1)
    with pytest.raises(ValueError, match="branch guidance"):
        compare(a, a, after_day=2)
    report = normal.read_report(a)
    with closing(open_snapshot(a / "final.sqlite3")) as db:
        job = next(
            e["job"]
            for e in report["run"]["events"]
            if "view" in e and e.get("uid") == MANAGER and e["day"] == 3 and "job" in e
        )
        job["records"][-1]["args"]["question"] = "伪造"
        with pytest.raises(ValueError, match="receipt"):
            window(db, report, 2)
