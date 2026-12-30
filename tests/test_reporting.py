"""An actual private repository plus negative regression and authorization checks."""

from contextlib import closing
from hashlib import sha1
import sqlite3

import pytest

from morpheus.simulation import company, reporting, employees
from morpheus.simulation.development import DEFAULT_BINARY, local_gitea
from morpheus.simulation.correspondence import Correspondence
from morpheus.simulation.recording import Tape
from morpheus.simulation.services import RecordedTools
from test_simulation_correspondence import Service, SENDER, READER, LETTER


def spec():
    return company.load_config(company.ENTERPRISE)["operations"]["reporting"]


def fixture(source):
    body = source.encode()
    return dict(
        path="service.py",
        content=source,
        commit="a" * 40,
        blob=sha1(b"blob " + str(len(body)).encode() + b"\0" + body).hexdigest(),
    )


@pytest.mark.parametrize(
    "extra",
    [
        "import os",
        "raise ValueError()",
        "print(1)",
        "def extra(): pass",
        "@staticmethod\ndef other(): return 1",
    ],
)
def test_report_rejects_untrusted_module(extra):
    s = spec()
    assert reporting.run_checks(s, fixture(s["source"] + "\n" + extra))["status"] == "unsupported"


def test_reporting_contract_executes_both_entrypoints_and_rejects_wrong_history():
    s = spec()
    bad = reporting.run_checks(s, fixture(s["source"]))
    assert bad["status"] == "failed"
    assert [r["passed"] for r in bad["checks"]] == [False, False, True, True]
    fixed = s["source"].replace("return 1", "return 2")
    assert reporting.run_checks(s, fixture(fixed))["status"] == "passed"
    broken = reporting.run_checks(s, fixture(fixed.replace("return original_period", "return 2")))
    assert broken["status"] == "failed" and not broken["checks"][2]["passed"]
    for expr in ["sum([1])", "report_period()", "(x for x in ())", "int.__class__", "1 + 1"]:
        assert (
            reporting.run_checks(s, fixture(s["source"].replace("return 1", "return " + expr)))[
                "status"
            ]
            == "unsupported"
        )
    with pytest.raises(ValueError, match="unverified"):
        reporting.run_checks(s, dict(fixture(fixed), content=s["source"]))
    facts = employees.operation_facts(dict(records=[dict(tool="test_report", ok=True, result=bad)]))
    assert facts["report_tests"][0]["status"] == "failed" and not facts["receipts"]


@pytest.mark.skipif(not DEFAULT_BINARY.is_file(), reason="requires local Gitea")
def test_live_gitea_reports_review_body_and_scoped_test_evidence_replays():
    s = spec()
    tape = Tape()
    with (
        closing(sqlite3.connect(":memory:")) as db,
        local_gitea(["beng-6", "engmgr-1"], source=s["source"]) as repo,
    ):
        company.generate(db, company.load_config(company.ENTERPRISE))
        svc = reporting.Reporting(db, s, RecordedTools(repo, tape))
        assert not svc.tools("supops-1")
        [check] = svc.tools("beng-6")
        lead, author = ({f.__name__: f for f in repo.tools(uid)} for uid in ["engmgr-1", "beng-6"])
        start = check("main")
        assert start["status"] == "failed"
        fix = author["commit_code"](
            start["commit"], s["source"].replace("return 1", "return 2"), "修正默认账期"
        )
        pr = author["open_pull"](fix["branch"], "账期", "兼容性")
        number = str(pr["number"])
        result = check(pr["commit"])
        assert result["status"] == "passed" and result["contract"] == start["contract"]
        assert check("main") == start
        review = lead["review_pull"](number, pr["commit"], "comment", "请核实原始账期")
        assert review["commit"] == result["commit"]
        assert author["read_pull"](number)["reviews"][0]["body"] == "请核实原始账期"
        replay = Tape(tape.entries)
        [again] = reporting.Reporting(db, s, RecordedTools(repo, replay)).tools("beng-6")
        assert again("main") == start and again(pr["commit"]) == result and again("main") == start
        assert replay.position == len(tape.entries) == 3
        db.execute("DELETE FROM account WHERE uid='beng-6' AND service='Gitea'")
        with pytest.raises(PermissionError):
            check("main")


def test_message_id_delimiters_never_change_recipient_or_identity():
    with closing(sqlite3.connect(":memory:")) as db:
        company.generate(db, company.load_config(company.ENTERPRISE))
        mail = Correspondence(db, Service())
        mid = mail.execute(SENDER, "send_mail", **LETTER)["message_id"]
        for token in [mid[1:-1], mid[:-1], mid[1:], mid]:
            assert mail.execute(READER, "read_mail", message_id=token)["message_id"] == mid
            assert "error" in mail.execute("sre-3", "read_mail", message_id=token)
        assert "error" in mail.execute(READER, "read_mail", message_id=mid[1:-1] + ".invalid")


@pytest.mark.skipif(not DEFAULT_BINARY.is_file(), reason="requires local Gitea")
def test_fresh_repository_preserves_commit_and_branch_identity():
    source = spec()["source"]
    attempts = []
    for _ in range(2):
        with local_gitea(["beng-6"], source=source, portable=True) as repo:
            tools = {fn.__name__: fn for fn in repo.tools("beng-6")}
            start = tools["read_code"]("main")
            fixed = source.replace("return 1", "return 2")
            changes = [tools["commit_code"](start["commit"], fixed, "账期修订") for _ in range(2)]
            assert changes[0]["branch"] != changes[1]["branch"]
            assert changes[0]["commit"] != changes[1]["commit"]
            assert tools["read_code"]("main") == start
            attempts.append((start, changes))
    assert attempts[0] == attempts[1]


def test_preview_requires_a_published_matching_and_still_readable_archive():
    from morpheus.simulation.storage import set_clock
    from morpheus.world import arrivals

    s = spec()

    class Repo:
        def tools(self, uid):
            def read_code(ref):
                return fixture(s["source"])

            return [read_code]

    with closing(sqlite3.connect(":memory:")) as db:
        cfg = company.load_config(company.ENTERPRISE)
        company.generate(db, cfg)
        arrivals.install(db)
        schedule = arrivals.schedule(cfg["growth"], 6, ongoing_from=1)
        row = next(e for e in schedule if e["key"] == "calendar/ac17-batch")
        svc = reporting.Reporting(db, s, Repo())
        svc.sample_checks_from = 1
        set_clock(db, 6, 540)
        [check] = svc.tools("beng-6")
        plain = check("main")
        assert "preview" not in plain and "N17" not in check.__doc__
        ref = arrivals.publish(db, row, 6, 1)
        svc.sample_checks_from = 7
        assert check("main") == plain
        set_clock(db, 7, 540)
        [check] = svc.tools("beng-6")
        assert "N17" in check.__doc__
        receipt = check("main")
        assert receipt["status"] == "failed"
        assert receipt["contract"] != plain["contract"] == receipt["function_contract"]
        assert receipt["preview"]["archive"] == ref
        assert [(r["sample"], r["actual"], r["passed"]) for r in receipt["preview"]["samples"]] == [
            ("N17", 1, False),
            ("H09", 1, True),
            ("H10", 2, True),
        ]
        assert not svc.tools("supops-1")
        db.execute("DELETE FROM reader WHERE employee='beng-6' AND ref=?", (ref,))
        assert check("main") == plain
        ref2 = arrivals.publish(db, row, 7, 1)
        assert check("main")["preview"]["archive"] == ref2
        assert check("main")["contract"] != receipt["contract"]
        arrivals.publish(db, dict(row, body=row["body"].replace("H09", "H99")), 7, 2)
        assert check("main") == plain


def test_sample_preview_computes_outputs_and_never_claims_unsupported_code_passed():
    s = spec()
    fixed = s["source"].replace("return 1", "return 2")
    broken = fixed.replace("return original_period", "return 2")
    valid, invalid, rejected = (
        reporting.run_checks(s, fixture(source), archive="R000000018@1")
        for source in (fixed, broken, "import os")
    )
    assert valid["status"] == "passed"
    assert [r["display"] for r in valid["preview"]["samples"]] == ["第 2 期", "第 1 期", "第 2 期"]
    assert invalid["status"] == "failed"
    assert not invalid["preview"]["samples"][1]["passed"]
    assert rejected["status"] == "unsupported" and not rejected["preview"]["samples"]
