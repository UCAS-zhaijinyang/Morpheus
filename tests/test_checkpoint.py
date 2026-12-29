"""Use scripted decisions against real local servers. No live model or external mail."""

from contextlib import closing
import json
import sqlite3

import pytest

from helpers import ToolTurns
from morpheus.simulation import (
    browser,
    checkpoint,
    company,
    development,
    greenmail,
    normal,
    restoration,
)
from morpheus.simulation.collaboration import Collaboration
from morpheus.simulation.snapshot import open_snapshot
from morpheus.simulation.storage import digest, encode
from scripts.audit_branches import audit


NOTE = "交接时分别核查候选提交和默认分支的回归记录。"
DOC = "doc:release:交接@"
FILE = "file:personal/engmgr-1:handoff.md@"
MAIL = "<colleague.2@internet.test>"
NOTICE = "验收范围已更新，补充交接范围。"


def test_missing_or_unconfirmed_collaboration_receipts_are_not_portable():
    with closing(sqlite3.connect(":memory:")) as db:
        Collaboration(db)
        db.execute("INSERT INTO service_event VALUES ('chat','1','confirmed')")
        success = dict(kind="Matrix.post", value=dict(event_id="confirmed"))
        restoration.check_links(db, [success])
        for rows in [
            [],
            [success, success],
            [success, dict(kind="Matrix.post", failure="OSError")],
            [
                success,
                dict(kind="CalDAV.book", value={"error": "unconfirmed", "event_id": "partial"}),
            ],
        ]:
            with pytest.raises(ValueError, match="collaboration"):
                restoration.check_links(db, rows)


class Probe(ToolTurns):
    days = []

    def __init__(self, name):
        super().__init__([])
        self.corrupt_next_review = False
        self.source = company.load_config(company.ENTERPRISE)["operations"]["reporting"]["source"]

    def usage(self):
        return {"test_double": True}

    def choose(self, prompt, *, response_format):
        v = json.loads(prompt.splitlines()[-1])
        if "receipts" in v:
            if self.corrupt_next_review:
                self.corrupt_next_review = False
                return "{} {}"
            return encode(dict(decision="accept", summary="确认", follow_up="核对后续记录"))
        uid, day, minute = v["employee"]["id"], v["clock"]["day"], v["clock"]["minute"]
        self.days.append(day)
        calls = []
        if day == 1 and minute == 540 and uid == "engmgr-1":
            self.corrupt_next_review = True
            calls = [
                ("send_mail", dict(recipient="beng-6", subject="第一封", body="已读")),
                ("send_mail", dict(recipient="beng-6", subject="第二封", body="待读")),
                ("post_message", dict(destination="release", text="组内交接")),
                ("post_message", dict(destination="beng-6", text="单独确认")),
                ("write", dict(ref=DOC + "0", text="首次记录")),
                ("write", dict(ref=DOC + "1", text="补充记录")),
                ("write", dict(ref=FILE + "0", text="个人备忘")),
                ("share", dict(ref=FILE + "1", recipient="beng-6")),
                (
                    "book_meeting",
                    dict(team="release", day="2", minute="630", duration="15", topic="交接"),
                ),
                ("open_issue", dict(title="复查", body="账期", assignee="beng-6")),
                ("propose_memory", dict(note=NOTE)),
            ]
        if day == 1 and minute == 540 and uid == "beng-6":
            calls = [
                ("read_mail", dict(message_id="<colleague.1@internet.test>")),
                ("comment_issue", dict(number="1", body="已查")),
                ("read_code", dict(ref="main")),
                (
                    "commit_code",
                    dict(content=self.source.replace("return 1", "return 2"), message="账期修订"),
                ),
                ("open_pull", dict(title="修订", body="分支测试")),
            ]
        if day == 1 and minute > 540 and uid == "engmgr-1":
            calls = [
                ("read_pull", dict(number="2")),
                ("review_pull", dict(number="2", decision="request_changes", body="待核验")),
            ]
        if day == 1 and minute > 540 and uid == "pleng-3":
            calls = [
                ("list_memory_proposals", {}),
                ("review_memory", dict(proposal="1", decision="publish", base="release-1")),
            ]
        if day == 1 and minute > 540 and uid == "sre-3":
            calls = [("request_record", dict(key="tenant-check"))]
        if day == 2 and minute == 540:
            if uid == "sre-3":
                calls = [
                    ("read_mail", dict(message_id=MAIL)),
                    ("read", dict(ref=DOC + "1")),
                    ("read", dict(ref=FILE + "1")),
                ]
            if uid == "engmgr-1" and any(
                n["description"] == NOTICE for n in v["notifications"]["changes"]
            ):
                calls = [("write", dict(ref=DOC + "2", text="仅新分支的修订"))]
            if uid == "beng-6":
                calls = [
                    ("read_mail", dict(message_id=MAIL)),
                    ("read_messages", {}),
                    ("list_calendar", dict(day="2")),
                    ("read", dict(ref=FILE + "1")),
                    ("read", dict(ref=DOC + "1")),
                    ("read", dict(ref=DOC + "2")),
                    ("read_issue", dict(number="1")),
                    ("read_pull", dict(number="2")),
                    ("retrieve_memory", dict(query="release")),
                    ("browse_page", dict(page="release-notes")),
                ]
        if day == 3 and minute == 540 and uid == "beng-6":
            calls = [("read", dict(ref=DOC + "3")), ("read_messages", {}), ("list_mail", {})]
        self.calls = iter(calls)
        return encode(
            dict(
                action="delegate" if calls else "wait",
                review=False,
                follow_up=None,
                project="brief" if uid == "sre-3" else "release",
                request="核对交接" if calls else "",
                reason="按职责核验",
            )
        )

    def generate(self, messages, tools=None, **kwargs):
        answer = super().generate(messages, tools, **kwargs)
        if answer.tool_call:
            fn = answer.tool_call["function"]
            dynamic = {
                "commit_code": ("base_commit", "commit"),
                "open_pull": ("branch", "branch"),
                "review_pull": ("commit", "commit"),
            }
            if fn["name"] in dynamic:
                last = next(m["content"] for m in reversed(messages) if m["role"] == "tool")
                name, key = dynamic[fn["name"]]
                fn["arguments"] = encode(
                    {**json.loads(fn["arguments"]), name: json.loads(last)[key]}
                )
        return answer


def records(report, day, uid):
    event = next(
        e
        for e in report["run"]["events"]
        if e["day"] == day and e["round"] == 1 and e["uid"] == uid
    )
    return event["job"]["records"]


@pytest.mark.skipif(
    not (greenmail.DEFAULT_JAR.exists() and development.DEFAULT_BINARY.exists()),
    reason="requires local enterprise services",
)
def test_complete_snapshot_with_isolated_branches_and_repeated_restore(tmp_path, monkeypatch):
    monkeypatch.setattr(normal, "CompanyModel", Probe)
    company_dir, base, frozen, ctrl, changed, final = (
        tmp_path / n for n in ["company", "run", "snapshot", "control", "changed", "final"]
    )
    company.create_company(company_dir, company.load_config(company.ENTERPRISE))
    normal.run(
        company_dir,
        base,
        days=1,
        rounds=2,
        roster=["beng-6", "engmgr-1", "pleng-3", "sre-3"],
        workers=1,
    )
    parent = normal.read_report(base)
    assert [e["format_retries"] for e in parent["run"]["events"] if "format_retries" in e] == [
        ["employee_review"]
    ]
    assert all(
        row["ok"] for e in parent["run"]["events"] for row in e.get("job", {}).get("records", [])
    )
    (base / ".env").write_text("MUST_NOT_COPY")
    # A changed grant view is dangerous even though the saved table rows are unchanged.
    with closing(sqlite3.connect(base / "final.sqlite3")) as db:
        original = db.execute("SELECT sql FROM sqlite_master WHERE name='accessible'").fetchone()[0]
        db.execute("DROP VIEW accessible")
        db.execute("CREATE VIEW accessible AS SELECT * FROM material")
        with pytest.raises(ValueError, match="schema"):
            checkpoint.freeze(base, frozen)
        assert not frozen.exists()
        db.execute("DROP VIEW accessible")
        db.execute(original)
    snap = checkpoint.freeze(base, frozen)
    assert snap == checkpoint.verify(frozen) and not (frozen / ".env").exists()
    assert snap["boundary"]["objects"] == dict(
        chat=2,
        shared_doc=2,
        meeting=1,
        workspace_file=1,
        workspace_share=1,
        mail=2,
        opened=1,
        gitea=dict(open_issue=1, comment_issue=1, commit_code=1, open_pull=1, review_pull=1),
    )
    assert snap["boundary"]["release"] == "release-2"
    monkeypatch.setattr(browser, "service_data", lambda: pytest.fail("must use frozen bulletins"))
    monkeypatch.setattr(normal, "service_data", lambda: pytest.fail("must use frozen bulletins"))
    with pytest.raises(FileExistsError):
        checkpoint.freeze(base, frozen)
    with pytest.raises(ValueError, match="extension"):
        normal.resume(frozen, ctrl, days=30)
    with pytest.raises(ValueError, match="inside snapshot"):
        normal.resume(frozen, frozen / "branch", days=1)
    with pytest.raises(ValueError, match="project lead"):
        normal.resume(frozen, ctrl, days=1, project_notice=["brief", "test"])
    Probe.days.clear()
    for branch, notice, versions in [(ctrl, None, 2), (changed, ["release", NOTICE], 3)]:
        result = normal.resume(frozen, branch, days=1, project_notice=notice)
        assert result["history"] == [snap["boundary"]]
        child = normal.read_report(branch)
        assert child["options"]["format_retry_from"] == parent["options"]["format_retry_from"] == 1
        assert child["tape"][: len(parent["tape"])] == parent["tape"]
        assert child["run"]["events"][:8] == parent["run"]["events"]
        assert all(not row["ok"] for row in records(child, 2, "sre-3"))
        rows = records(child, 2, "beng-6")
        assert all(row["ok"] for row in rows)
        assert rows[0]["result"]["body"].strip() == "待读"
        assert [r["text"] for r in rows[1]["result"]["messages"]] == ["组内交接", "单独确认"]
        assert rows[2]["result"]["meetings"][0]["topic"] == "交接"
        assert rows[4]["result"]["body"] == "首次记录" and rows[5]["result"]["body"] == "补充记录"
        assert rows[6]["result"]["comments"][0]["body"] == "已查"
        assert rows[7]["result"]["reviews"][0]["body"] == "待核验"
        assert NOTE in rows[8]["result"]["entries"] and rows[8]["release"] == "release-2"
        assert "2.4" in rows[9]["result"]["text"]
        with closing(open_snapshot(branch / "final.sqlite3")) as db:
            assert db.execute("SELECT count(*) FROM shared_doc").fetchone()[0] == versions
            assert (
                db.execute("""SELECT day,turn FROM business_response JOIN business_publication USING(ref)
                                  WHERE business_response.stream='reply/tenant-check'""").fetchall()
                == [(2, 1)]
            )
    assert Probe.days == [2] * 16 and checkpoint.verify(frozen) == snap
    pair = audit(frozen, [ctrl, changed])
    a, b = pair["branches"]
    assert pair["boundary"] == snap["boundary"]
    assert a["notice"] is None and b["notice"]["recipient"] == "engmgr-1"
    assert a["format_retry_from"] == b["format_retry_from"] == 1
    assert not a["format_retries"] and not b["format_retries"]
    assert b["notice"]["observations"] == [
        dict(day=2, round=1, status="reviewed", project="release")
    ]
    assert a["carryover"]["prior_peer_channel_contacts"] == dict(file=1, document=2, mail=1, chat=2)
    assert a["carryover"]["git_reads_of_prior_writes"] == dict(read_pull=1, read_issue=1)
    assert a["carryover"]["pending_then_delivered"] == 1
    assert not a["writes"] and b["writes"] == dict(edit_document=1)
    with pytest.raises(ValueError, match="duplicate"):
        audit(frozen, [ctrl, ctrl])
    twice = tmp_path / "snapshot2"
    second = checkpoint.freeze(changed, twice)
    assert normal.resume(twice, final, days=1)["history"] == [snap["boundary"], second["boundary"]]
    rows = records(normal.read_report(final), 3, "beng-6")
    assert rows[0]["result"]["body"] == "仅新分支的修订"
    assert not rows[1]["result"]["messages"] and all(
        r["opened"] for r in rows[2]["result"]["messages"]
    )
    assert normal.verify(ctrl)["history"] == [snap["boundary"]]
    with pytest.raises(ValueError, match="direct continuation"):
        audit(frozen, [final])
    # A child is independently replayable; a damaged source cannot start more work.
    (frozen / "progress.jsonl").write_text("")
    with pytest.raises(ValueError, match="checksums"):
        normal.resume(frozen, tmp_path / "broken", days=1)
    assert not (tmp_path / "broken").exists()
    assert normal.verify(final)["verified"]
    report = normal.read_report(final)
    report["history"][0]["trace"] = "bad"
    (final / "results.json").write_text(encode(report))
    (final / "results.sha256").write_text(digest(report))
    with pytest.raises(ValueError, match="branch history mismatch"):
        normal.verify(final)
