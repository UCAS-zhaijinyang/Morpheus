"""Confirmed private handoffs, role-specific follow-up, and archived continuation."""

from contextlib import closing
import json
import sqlite3

import pytest

from helpers import ToolTurns
from scripts.audit_information import check_handoffs
from test_product_flow import office

from morpheus.simulation import checkpoint, company, normal, releases
from morpheus.simulation.assistant import delegate
from morpheus.simulation.snapshot import open_snapshot
from morpheus.simulation.storage import digest, encode, set_clock, state
from morpheus.world import information, ledger, product, provenance

MANAGER, ENGINEER, USER = "engmgr-1", "pleng-3", "t1sup-5"
EVENT = "event:D1-1@1"
QUESTION = (
    "ask_information",
    dict(recipient="source", reference=EVENT, question="检索是否影响业务？"),
)
ANSWER = (
    "reply_information",
    dict(request="exchange:1@1", decision="provided", answer="已手工核对。"),
)
OPEN = ("read_information", dict(ref="exchange:1@1"))
READ = ("read_information", dict(ref=EVENT))
MISS = ("retrieve_memory", dict(query="无关私有检索 7384129 猕猴桃"))


@pytest.fixture
def offices():
    with closing(sqlite3.connect(":memory:")) as db:
        company.generate(db, company.load_config(company.INFORMATION))
        ledger.install(db)
        provenance.install(db)
        information.install(db)
        set_clock(db, 1, 540)
        counter = 0

        def run(uid, team, *calls):
            nonlocal counter
            counter += 1
            name = f"run-{counter}"
            day = state(db)["day"]

            def commit(job, _started):
                ledger.record_latest(db, job, day, 1)
                product.capture(db, "harness", day, job, len(job["records"]))

            job = delegate(
                db,
                uid,
                "核对本人资料",
                name,
                ToolTurns(calls),
                work_id=team,
                extensions=[information.Information(db, team, name, "harness")],
                on_action=commit,
            )
            assert not job.get("error") and len(job["records"]) == len(calls)
            return job["records"]

        yield db, run


def test_inquiry_availability_and_isolation(offices):
    db, run = offices
    assert not run(USER, "brief", MISS)[0]["ok"]
    assert not run(MANAGER, "harness", READ)[0]["ok"]
    set_clock(db, 2, 540)
    assert not run(USER, "brief", READ)[0]["ok"]
    catalog, before, source, scoped, duplicate = run(
        MANAGER,
        "harness",
        ("list_information", dict(kind="event")),
        QUESTION,
        READ,
        QUESTION,
        QUESTION,
    )
    assert [x["ref"] for x in catalog["result"]["items"]] == [EVENT]
    assert not before["ok"] and not duplicate["ok"]
    assert source["ok"] and scoped["ok"]
    assert "7384129" not in encode(source) and USER not in encode(source)
    assert information.pending(db, USER)["brief"][0]["role"] == "reply_due"
    assert information.pending(db, MANAGER)["harness"][0]["role"] == "awaiting_reply"
    assert not information.pending(db, ENGINEER)
    assert not run(ENGINEER, "harness", OPEN)[0]["ok"]
    assert not run(MANAGER, "release", OPEN)[0]["ok"]
    early, opened, rejected, accepted, repeated = run(
        USER,
        "brief",
        ANSWER,
        OPEN,
        ("reply_information", dict(ANSWER[1], answer="请查看 doc:brief:内部@1")),
        ANSWER,
        ANSWER,
    )
    assert not early["ok"] and not rejected["ok"] and not repeated["ok"]
    assert opened["result"]["attributes"]["own_operation"]["tool"] == "retrieve_memory"
    assert not opened["result"]["references"] and accepted["ok"]
    assert not information.pending(db, USER)
    assert information.pending(db, MANAGER)["harness"][0]["role"] == "reply_available"
    answer = run(MANAGER, "harness", ("read_information", dict(ref="exchange:1@2")))[0]["result"]
    assert answer["references"] == ["exchange:1@1"] and answer["creator"] == "source"
    assert USER not in encode(answer) and not information.pending(db, MANAGER)
    assert db.execute("SELECT count(*) FROM inquiry").fetchone() == (1,)
    assert db.execute("SELECT count(*) FROM inquiry_reply").fetchone() == (1,)


def test_project_reference_needs_native_read_and_live_permission(offices):
    db, run = offices
    ref = next(
        x["ref"] for x in information.records(db, MANAGER, "harness") if x["type"] == "document"
    )
    ask = ("ask_information", dict(recipient=ENGINEER, question="核对适用范围", reference=ref))
    bad, native, good = run(MANAGER, "harness", ask, ("read", dict(ref=ref)), ask)
    assert not bad["ok"] and native["ok"] and good["ok"]
    assert run(ENGINEER, "harness", OPEN)[0]["result"]["references"] == [ref]
    db.execute("DELETE FROM reader WHERE ref=? AND employee=?", (ref, ENGINEER))
    assert run(ENGINEER, "harness", OPEN)[0]["result"]["references"] == []
    another = ("ask_information", dict(ask[1], question="补充依据"))
    assert not run(MANAGER, "harness", another)[0]["ok"]
    assert not run(ENGINEER, "harness", ("read", dict(ref=ref)))[0]["ok"]
    assert not run(ENGINEER, "harness", ("read_information", dict(ref=ref)))[0]["ok"]


def test_multiple_questions_remain_independent_across_replies_and_revocation(offices):
    db, run = offices
    question = ("ask_information", dict(recipient=ENGINEER, question="能否核对该版本？"))
    follow_up = ("ask_information", dict(recipient=ENGINEER, question="需要哪些权限？"))
    assert all(r["ok"] for r in run(MANAGER, "harness", question, follow_up))
    assert all(r["ok"] for r in run(ENGINEER, "harness", OPEN, ANSWER))
    pending = information.pending(db, MANAGER)["harness"]
    assert [(r["ref"], r["role"]) for r in pending] == [
        ("exchange:1@2", "reply_available"),
        ("exchange:2@1", "awaiting_reply"),
    ]
    assert information.pending(db, ENGINEER)["harness"] == [
        dict(ref="exchange:2@1", since=1, role="reply_due")
    ]
    db.execute("DELETE FROM group_member WHERE uid=? AND team='harness'", (ENGINEER,))
    assert not information.pending(db, ENGINEER)


class ScheduledStaff(ToolTurns):
    """Known actions only. No model or service outcome is inferred from this fixture."""

    def usage(self):
        return {"test_double": True}

    def choose(self, prompt, *, response_format):
        view = json.loads(prompt.splitlines()[-1])
        if "receipts" in view:
            return encode(dict(decision="accept", summary="按实际回执记录", follow_up=""))
        if "stage" in view:
            fields = response_format["json_schema"]["schema"]["properties"]
            return encode({**dict.fromkeys(fields), "text": "跟进公开事项。"})
        uid, day, morning = (
            view["employee"]["id"],
            view["clock"]["day"],
            view["clock"]["minute"] == 540,
        )
        project, calls = {
            (USER, 1, True): ("brief", [MISS]),
            (MANAGER, 2, True): ("harness", [READ, QUESTION]),
            (USER, 3, True): ("brief", [OPEN, ANSWER]),
            (MANAGER, 3, False): ("harness", [("read_information", dict(ref="exchange:1@2"))]),
        }.get((uid, day, morning), ("", []))
        self.calls = iter(calls)
        return encode(
            dict(
                action="delegate" if calls else "wait",
                project=project,
                request="根据授权核实业务情况" if calls else "",
                reason="履职",
                review=False,
                follow_up=None,
            )
        )


def test_cross_project_follow_up_survives_snapshot_and_replay(tmp_path, monkeypatch):
    src, a, snap, b = (tmp_path / k for k in ("origin", "a", "snap", "b"))
    company.create_company(src, company.load_config(company.INFORMATION))
    monkeypatch.setattr(normal, "CompanyModel", lambda _: ScheduledStaff([]))
    monkeypatch.setattr(normal, "services", office)
    normal.run(src, a, workers=1, days=2)
    checkpoint.freeze(a, snap)
    normal.resume(snap, b, days=1)
    assert normal.verify(b)["verified"]
    events = normal.read_report(b)["run"]["events"]
    views = {(e["day"], e["round"], e["uid"]): e["view"]["handoffs"] for e in events if "view" in e}
    assert views[3, 1, USER]["brief"][0]["role"] == "reply_due"
    assert views[3, 2, MANAGER]["harness"][0]["role"] == "reply_available"
    with closing(open_snapshot(b / "final.sqlite3")) as db:
        assert not information.pending(db, MANAGER) and not information.pending(db, USER)
        assert db.execute("SELECT count(*) FROM inquiry_reply").fetchone() == (1,)
        assert releases.release(db)["release"] == "release-1"
        assert check_handoffs(db, events, 3) == 48
        views[3, 1, USER].clear()
        with pytest.raises(ValueError, match="private handoff"):
            check_handoffs(db, events, 3)


def test_collaboration_has_no_parallel_assignment_system(tmp_path, monkeypatch):
    class Probe(ScheduledStaff):
        def generate(self, messages, tools=None, **kwargs):
            names = {t["function"]["name"] for t in tools}
            assert {"ask_information", "reply_information", "post_message", "share"} <= names
            assert not any("work_request" in name for name in names)
            return super().generate(messages, tools, **kwargs)

    src, run = tmp_path / "company", tmp_path / "run"
    company.create_company(src, company.load_config(company.INFORMATION))
    monkeypatch.setattr(normal, "CompanyModel", lambda _: Probe([]))
    monkeypatch.setattr(normal, "services", office)
    normal.run(src, run, workers=1, days=1)
    report = normal.read_report(run)
    assert report["format"] == normal.ARCHIVE_FORMAT
    events = report["run"]["events"]
    assert any(e.get("job", {}).get("records") for e in events)
    for event in events:
        if "view" in event:
            assert set(event["view"]["coordination"]) == {"minutes", "archives", "improvements"}
    with closing(open_snapshot(run / "final.sqlite3")) as db:
        objects = {name for name, in db.execute("SELECT name FROM sqlite_master")}
        assert not {"work_request", "work_revision", "work_request_head"} & objects

    # Old tool catalogs and schemas must not be silently accepted as new runs.
    report["format"] = "morpheus-6.3"
    (run / "results.json").write_text(encode(report))
    (run / "results.sha256").write_text(digest(report))
    with pytest.raises(ValueError, match="pre-6.13"):
        normal.read_report(run)


def test_directory_uses_delegation_version_and_actual_mounts(offices):
    db, _ = offices

    def directory(delegation, mounted=None):
        ext = information.Information(db, "harness", delegation, "harness", mounted=mounted)
        tools = {f.__name__: f for f in ext.tools(MANAGER)}
        return tools["list_information"]("document")["items"]

    releases.begin(db, MANAGER, "harness", "old")
    assert directory("old") and not directory("old", {"Collaboration"})
    definition = releases.release(db)["components"]["Tool"]["definition"]
    definition["declared"].remove("Files")
    releases.publish(db, ENGINEER, "Tool", "release-1", definition, at="D1 540")
    releases.begin(db, MANAGER, "harness", "new")
    assert directory("old") and not directory("new")


def test_source_reply_keeps_company_identifiers_private(offices):
    db, run = offices
    run(USER, "brief", MISS)
    set_clock(db, 2, 540)
    run(MANAGER, "harness", READ, QUESTION)
    signature = db.execute("SELECT mailbox FROM employee WHERE id=?", (USER,)).fetchone()[0]
    responses = run(
        USER,
        "brief",
        OPEN,
        *[
            ("reply_information", dict(ANSWER[1], answer=body))
            for body in (f"已核对，{USER}", signature, "请查看 event:D1-1@1")
        ],
        ("reply_information", dict(ANSWER[1], decision="declined", answer="不方便提供")),
    )
    assert [r["ok"] for r in responses] == [True, False, False, False, True]
    assert db.execute("SELECT decision FROM inquiry_reply").fetchone() == ("declined",)


def test_new_profile_changes_one_switch_and_keeps_old_enterprises_unchanged():
    baseline = company.load_config(company.PRODUCT)
    flow = company.load_config(company.INFORMATION)
    assert flow["operations"].pop("information_flow") is True
    assert flow == baseline
    for invalid in (False, 1, "true"):
        flow["operations"]["information_flow"] = invalid
        with pytest.raises(ValueError, match="information flow"):
            company.validate(flow)
    legacy = company.load_config(company.ENTERPRISE)
    legacy["operations"]["information_flow"] = True
    with pytest.raises(ValueError, match="information flow"):
        company.validate(legacy)
