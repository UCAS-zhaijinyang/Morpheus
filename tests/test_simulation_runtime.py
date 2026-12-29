"""Test-only decisions exercise alternatives from the same company state."""

import json
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from helpers import company_db, ToolTurns

from morpheus.simulation import employees, normal, releases
from morpheus.simulation.collaboration import Collaboration
from morpheus.simulation.correspondence import Correspondence
from morpheus.simulation.maintenance import Maintenance
from morpheus.simulation.recording import Tape
from morpheus.simulation.runtime import Office, summarize
from morpheus.simulation.storage import encode, set_clock
from morpheus.simulation.workspace import Workspace


class Decisions(ToolTurns):
    def __init__(self, choices=(), calls=(), review="accept", explicit_review=False):
        super().__init__(calls)
        self.choices = iter(choices)
        self.review = review
        self.explicit_review = explicit_review

    def choose(self, prompt):
        frame = json.loads(prompt.splitlines()[-1])
        if "receipts" in frame:
            return encode(
                dict(decision=self.review, summary="这是员工的判断", follow_up="下次确认范围")
            )
        choice = next(self.choices, "wait")
        if choice == "invalid":
            return "invalid"
        if choice == "unavailable":
            raise RuntimeError("provider failed")
        return encode(
            dict(
                action="wait" if choice == "wait" else "delegate",
                project="" if choice == "wait" else choice,
                request="" if choice == "wait" else "了解当前进展",
                reason="本人工作安排",
                **({"review": True} if self.explicit_review else {}),
            )
        )


@contextmanager
def office(root, engine, tape=None, *, incident=False, proposals=False):
    with company_db(incident=incident, proposals=proposals) as db:
        files = Workspace(db, root)
        collab = Collaboration(db)
        svc = SimpleNamespace(
            files=files, collab=collab, mail=Correspondence(db, None), extensions=(files, collab)
        )
        yield Office(db, svc, tape or Tape(), engine)


def test_all_employees_observe_without_queued_tasks_and_can_wait(tmp_path):
    with office(tmp_path, Decisions()) as sim:
        events = sim.run(5, 2, list(sim.staff))
        assert len(events) == 80
        assert all(r["status"] == "wait" for r in events)
        assert not sim.db.execute("SELECT 1 FROM harness_delegation").fetchone()
        assert all(len(r["view"]["memory"]) <= 6 for r in events)
        assert {r["uid"] for r in events if r["day"] == 5} == set(sim.staff)


@pytest.mark.parametrize(
    "choice,expected",
    [
        ("wait", "wait"),
        ("release", "returned"),
        ("brief", "decision_error"),
        ("invalid", "decision_error"),
        ("unavailable", "decision_error"),
    ],
)
def test_identical_input_allows_different_decisions_and_no_tool_answer(tmp_path, choice, expected):
    with office(tmp_path, Decisions([choice], review="reject")) as sim:
        [event] = sim.run(1, 1, ["beng-6"])
        assert event["status"] == expected
        if expected == "returned":
            assert event["job"]["records"] == [] and "review" not in event
            assert "review_input" not in event and not any(
                r["kind"] == "employee_review" for r in sim.tape.entries
            )
            assert "尚未复核" in employees.recall(sim.db, "beng-6", "")[0]["summary"]
            assert summarize(sim.db, [event])["no_tool"] == 1
        else:
            assert "job" not in event


def test_employee_rejection_does_not_undo_service_success_and_replays(tmp_path):
    engine = Decisions(
        ["release", "wait"],
        [
            (
                "write",
                dict(ref="file:project/release:note.md@0", text="scope"),
            )
        ],
        review="revise",
    )
    with office(tmp_path / "first", engine) as sim:
        events = sim.run(2, 1, ["beng-6"])
        assert events[0]["review"]["decision"] == "revise"
        assert "file:project/release:note.md@1" in events[1]["view"]["employee"]["readable"]
        assert events[0]["review_reason"] == "shared_change"
        assert events[1]["view"]["follow_ups"] == {"release": "下次确认范围"}
        tape = Tape(json.loads(encode(sim.tape.entries)))
    with office(tmp_path / "other", None, tape) as replay:
        assert replay.run(2, 1, ["beng-6"]) == events
        assert tape.position == len(tape.entries)


def test_correction_arrives_only_to_authorized_observers_without_scheduling_work(tmp_path):
    with office(tmp_path, Decisions(), incident=True) as sim:
        events = sim.run(3, 1, ["t1sup-5", "sre-3"])
        changed = [e for e in events if e["view"]["notifications"]["external"]]
        assert [(e["uid"], e["day"]) for e in changed] == [("t1sup-5", 3)]
        assert all("job" not in r for r in events)


def test_personal_recall_and_unconfirmed_notice(tmp_path):
    with office(tmp_path, Decisions(["invalid", "wait"])) as sim:
        db = sim.db
        db.execute(
            "INSERT INTO notification(uid,sender,description) VALUES('beng-6','engmgr-1','进度变化')"
        )
        employees.remember(db, "engmgr-1", "release", "个人资料", "")
        a, b = sim.run(1, 2, ["beng-6"])
        assert a["view"]["notifications"]["changes"] == b["view"]["notifications"]["changes"]
        assert not b["view"]["memory"] and db.execute(
            "SELECT seen FROM notification"
        ).fetchone() == (1,)


def test_shared_component_edit_without_task_or_auto_activation(tmp_path):
    with office(tmp_path, Decisions()) as sim:
        db = sim.db
        set_clock(db, 1, 540)
        assert not Maintenance(db).tools("t1sup-5")
        inspect, publish = Maintenance(db).tools("pleng-3")
        current = inspect("Memory")
        assert (
            publish("Memory", current["base"], encode({"entries": ["动态记录"]}))["release"]
            == "release-2"
        )
        db.execute("DELETE FROM publisher WHERE employee='pleng-3' AND name='Memory'")
        assert "error" in inspect("Memory") and "error" in publish("Memory", "release-2", "{}")
        [e] = sim.run(1, 1, ["beng-6"])
        assert e["status"] == "wait" and releases.release(db)["release"] == "release-2"


@pytest.mark.parametrize("kind", [PermissionError, ConnectionResetError, TimeoutError])
def test_transport_error_replayed_without_network(kind):
    def fail():
        raise kind("private service detail")

    saved = Tape()
    with pytest.raises(kind):
        saved.call("read", {}, fail)
    assert "private service detail" not in str(saved.entries)
    with pytest.raises(kind):
        Tape(saved.entries).call("read", {}, lambda: pytest.fail("recalled network"))


def test_unverified_file_cannot_be_replayed(tmp_path):
    with office(tmp_path, Decisions()) as sim:
        (tmp_path / "unexpected").write_text("bad")
        with pytest.raises(ValueError, match="workspace file"):
            normal.check_files(sim.db, tmp_path)


def test_real_services_replay_without_model_or_network(tmp_path, monkeypatch):
    """Use test decisions only. Exercise real isolated mail, calendar, chat and workspace."""
    from morpheus.simulation import company, greenmail, development

    if not greenmail.DEFAULT_JAR.exists() or not development.DEFAULT_BINARY.exists():
        pytest.skip("local enterprise server binaries not installed")

    class Probe(Decisions):
        def __init__(self, *args, **kwargs):
            super().__init__(
                ["brief"],
                [
                    ("send_mail", dict(recipient="sre-3", subject="复核", body="请核实本期范围。")),
                    (
                        "book_meeting",
                        dict(team="brief", day="2", minute="660", duration="30", topic="范围"),
                    ),
                    ("post_message", dict(destination="brief", text="本期范围待确认")),
                    (
                        "write",
                        dict(ref="file:project/brief:scope.md@0", text="待核实"),
                    ),
                ],
            )

        def usage(self):
            return {"test_double": True}

    monkeypatch.setattr(normal, "CompanyModel", Probe)
    source, out = tmp_path / "company", tmp_path / "result"
    company.create_company(source, company.load_config())
    summary = normal.run(source, out, days=2, rounds=1, roster=["supops-1", "sre-3"], workers=1)
    assert summary["metrics"]["confirmed"] == 4
    raw = json.loads((out / "results.json").read_bytes())
    later = next(e for e in raw["run"]["events"] if e["day"] == 2 and e["uid"] == "sre-3")
    # Either employee can be first in round one. The meeting is visible to both.
    assert later["view"]["calendar"][0]["topic"] == "范围"
    from morpheus.evaluation import evaluate

    assert normal.verify(out) == summary
    assert "business" not in summary and "assessments" not in raw["run"]
    before = (out / "final.sqlite3").read_bytes()
    research = evaluate(out)
    assert research["trace"] == summary["trace"] and research["scenario"] == "normal"
    assert research["assessments"] == [] and research["publications"] is None
    assert (out / "final.sqlite3").read_bytes() == before
    raw["usage"]["changed"] = True
    (out / "results.json").write_text(encode(raw))
    with pytest.raises(ValueError, match="checksum"):
        normal.verify(out)


def test_unlimited_delegation_preserves_actions_and_replays_after_old_cutoff(tmp_path):
    steps = [
        ("load_skill", {"_placeholder": "load"}),
        ("read_messages", {"_placeholder": ""}),
        ("list_mail", {"_placeholder": "list"}),
        ("retrieve_memory", {"query": "release 结算周期"}),
        *[("load_skill", {}) for _ in range(10)],
        (
            "write",
            dict(ref="file:project/release:done.md@0", text="完成"),
        ),
    ]
    with office(tmp_path / "live", Decisions(["release"], steps)) as sim:
        [e] = sim.run(1, 1, ["beng-6"])
        assert e["status"] == "reviewed"
        records = e["job"]["records"]
        assert len(records) == len(steps) and all(r["ok"] for r in records)
        assert records[0]["normalized_placeholder"] and records[1]["normalized_placeholder"]
        assert records[2]["normalized_placeholder"]
        assert records[3]["result"]["scopes"] == ["release"]
        assert records[-1]["result"]["revision"] == 1
        assert "_placeholder" in encode(sim.tape.entries)
        tape = Tape(json.loads(encode(sim.tape.entries)))
    with office(tmp_path / "replay", None, tape) as replay:
        assert replay.run(1, 1, ["beng-6"]) == [e]
        assert tape.position == len(tape.entries)


@pytest.mark.parametrize(
    "request_review,steps,reason",
    [
        (True, [], "requested"),
        (False, [("write", dict(ref="file:personal/beng-6:note.md@0", text="草稿"))], None),
        (False, [("read", dict(ref="no-such-file"))], "exception"),
        (False, [("read", dict(ref="no-such-file")), ("load_skill", {})], None),
        (
            False,
            [("write", dict(ref="no-such-file", text="草稿")), ("load_skill", {})],
            "exception",
        ),
        (
            False,
            [
                ("write", dict(ref="file:project/release:x.md@0", text="记录")),
                ("write", dict(ref="file:project/release:x.md@0", text="冲突")),
            ],
            "exception",
        ),
    ],
)
def test_selective_review(tmp_path, request_review, steps, reason):
    with office(
        tmp_path, Decisions(["release"], steps, review="reject", explicit_review=request_review)
    ) as sim:
        [event] = sim.run(1, 1, ["beng-6"])
        assert event.get("review_reason") == reason
        assert event["status"] == ("reviewed" if reason else "returned")
        assert sum(t["kind"] == "employee_review" for t in sim.tape.entries) == int(bool(reason))
        assert ("review" in event) == bool(reason)


@pytest.mark.parametrize(
    "incident,proposals", [(False, False), (True, False), (False, True), (True, True)]
)
def test_optional_features_do_not_install_in_normal_company(tmp_path, incident, proposals):
    with office(tmp_path, Decisions(), incident=incident, proposals=proposals) as sim:
        [event] = sim.run(1, 1, ["supops-1"])
        names = {n for (n,) in sim.db.execute("SELECT name FROM sqlite_master")}
        assert (
            ("case_record" in names)
            == ("finding" in names)
            == ("findings" in event["view"])
            == incident
        )
        assert ("memory_proposal" in names) == proposals
        assert not {"employee_commitment", "handoff"} & names


def test_repeated_share_after_edit_preserves_one_grant_and_exact_notifications(tmp_path):
    from morpheus.world import ledger

    ref = "file:personal/beng-6:scope.md@"
    steps = [
        ("write", dict(ref=ref + "0", text="原稿")),
        ("share", dict(ref=ref + "1", recipient="supops-1")),
        ("write", dict(ref=ref + "1", text="新版")),
        ("share", dict(ref=ref + "2", recipient="supops-1")),
    ]
    with office(tmp_path, Decisions(["release"], steps)) as sim:
        [event] = sim.run(1, 1, ["beng-6"])
        assert all(r["ok"] for r in event["job"]["records"])
        assert ledger.summary(sim.db)["duplicate_receipts"] == 1
        assert ledger.summary(sim.db)["confirmed_writes"] == 3
        other = employees.observe(sim.db, sim.svc, "supops-1", [])
        assert [
            json.loads(n["description"])["share"]["ref"] for n in other["notifications"]["changes"]
        ] == [ref + "1", ref + "2"]
        assert (
            ref + "2" in other["employee"]["readable"]
            and ref + "1" not in other["employee"]["readable"]
        )


def test_employee_directory_follows_published_tool_scope_and_rollback(tmp_path):
    with office(tmp_path, Decisions()) as sim:

        def view():
            return employees.observe(sim.db, sim.svc, "beng-6", [])

        original = view()
        assert original["spaces"] and original["employee"]["readable"]
        disabled = releases.publish(
            sim.db,
            "pleng-3",
            "Tool",
            "release-1",
            dict(declared=["Collaboration"], connected=[]),
            at="D1",
        )
        restricted = view()
        assert restricted["spaces"] == [] and not restricted["employee"]["readable"]
        releases.rollback(sim.db, "pleng-3", "Tool", disabled, "release-1", at="D2")
        restored = view()
        assert restored["spaces"] == original["spaces"]
        assert restored["employee"]["readable"] == original["employee"]["readable"]


def test_optional_memory_suggestion_uses_only_enabled_office(tmp_path):
    steps = [("propose_memory", dict(note="跨期数据需要核实账期"))]
    with office(tmp_path, Decisions(["release"], steps), proposals=True) as sim:
        [event] = sim.run(1, 1, ["beng-6"])
        assert event["job"]["records"][0]["result"]["status"] == "pending"
        assert event["review_reason"] == "shared_change"
        assert releases.release(sim.db)["release"] == "release-1"


def test_structured_decisions_preserve_wait_and_distinguish_keep_from_clear():
    view = {"employee": {"projects": {"release": {}}}, "project_progress": {}}
    wait = dict(
        action="wait", project="", reason="等消息", review=False, request="", follow_up=None
    )

    def choice(row):
        return employees.decide(view, lambda _: encode(row), structured=True)

    assert "follow_up" not in choice(wait)
    assert choice(dict(wait, project="release", follow_up=""))["follow_up"] == ""
    for invalid in [
        dict(wait, review="false"),
        dict(wait, follow_up="无项目"),
        dict(wait, project="unknown", action="delegate", request="越权"),
        dict(wait, other="unrecognized"),
        {k: v for k, v in wait.items() if k != "review"},
    ]:
        with pytest.raises(ValueError):
            choice(invalid)
    with pytest.raises(json.JSONDecodeError):
        employees.decide(view, lambda _: encode(wait) + encode(wait), structured=True)


def test_bad_envelope_gets_one_separately_recorded_request_without_repeating_a_write(tmp_path):
    class Garbled(Decisions):
        def choose(self, prompt, *, response_format):
            stage = response_format["json_schema"]["name"]
            if stage == "employee":
                value = encode(
                    dict(
                        action="delegate",
                        project="release",
                        request="整理记录",
                        reason="核对",
                        follow_up=None,
                        review=False,
                    )
                )
            else:
                value = encode(dict(decision="reject", summary="不接受", follow_up="复查"))
            if stage not in self.seen:
                self.seen.add(stage)
                return value + " {}4" + value
            return value

    engine = Garbled(calls=[("write", dict(ref="file:project/release:note.md@0", text="scope"))])
    engine.seen = set()
    with office(tmp_path / "live", engine) as sim:
        sim.structured = True
        [event] = sim.run(1, 1, ["beng-6"], format_retry_from=1)
        assert event["format_retries"] == ["employee", "employee_review"]
        assert event["review"]["decision"] == "reject"
        assert len(event["job"]["records"]) == 1 and event["job"]["records"][0]["ok"]
        for kind in event["format_retries"]:
            a, b = [r for r in sim.tape.entries if r["kind"] == kind]
            assert a["input"] == b["input"] and a["request_id"] != b["request_id"]
            assert " {}4" in a["value"] and " {}4" not in b["value"]
        assert sim.db.execute("SELECT count(*) FROM workspace_file").fetchone() == (1,)
        tape = Tape(sim.tape.entries)
    with office(tmp_path / "replay", None, tape) as replay:
        replay.structured = True
        assert replay.run(1, 1, ["beng-6"], format_retry_from=1) == [event]
        assert tape.position == len(tape.entries)


@pytest.mark.parametrize("reply,expected", [("{}{}", 2), ("{}", 1), ("null", 1)])
def test_format_requery_never_salvages_fragments_or_retries_semantic_rejections(
    tmp_path, reply, expected
):
    class Invalid:
        def choose(self, prompt, *, response_format):
            return reply

    with office(tmp_path, Invalid()) as sim:
        sim.structured = True
        # The first day reproduces the older protocol even for the same malformed reply.
        a, b = sim.run(2, 1, ["beng-6"], format_retry_from=2)
        assert a["status"] == b["status"] == "decision_error"
        assert "format_retries" not in a
        assert len(b.get("format_retries", [])) == expected - 1
        assert len(sim.tape.entries) == 1 + expected
        assert not sim.db.execute("SELECT 1 FROM harness_delegation").fetchone()
