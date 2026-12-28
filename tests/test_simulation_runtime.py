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
    def __init__(self, choices=(), calls=(), review="accept"):
        super().__init__(calls)
        self.choices = iter(choices)
        self.review = review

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
            )
        )


@contextmanager
def office(root, engine, tape=None):
    with company_db() as db:
        files = Workspace(db, root)
        collab = Collaboration(db)
        svc = SimpleNamespace(
            files=files, collab=collab, mail=Correspondence(db, None), extensions=(files, collab)
        )
        yield Office(db, svc, tape or Tape(), engine)


def test_all_employees_observe_without_queued_tasks_and_can_wait(tmp_path):
    with office(tmp_path, Decisions()) as sim:
        events = sim.run(5, 2, list(sim.staff), [])
        assert len(events) == 80
        assert all(r["status"] == "wait" for r in events)
        assert not sim.db.execute("SELECT 1 FROM harness_delegation").fetchone()
        assert all(len(r["view"]["memory"]) <= 6 for r in events)
        assert {r["uid"] for r in events if r["day"] == 5} == set(sim.staff)


@pytest.mark.parametrize(
    "choice,expected",
    [
        ("wait", "wait"),
        ("release", "reviewed"),
        ("brief", "decision_error"),
        ("invalid", "decision_error"),
        ("unavailable", "decision_error"),
    ],
)
def test_identical_input_allows_different_decisions_and_no_tool_answer(tmp_path, choice, expected):
    with office(tmp_path, Decisions([choice], review="reject")) as sim:
        [event] = sim.run(1, 1, ["beng-6"], [])
        assert event["status"] == expected
        if expected == "reviewed":
            assert event["job"]["records"] == [] and event["review"]["decision"] == "reject"
            assert summarize(sim.db, [event])["no_tool"] == 1
        else:
            assert "job" not in event


def test_employee_rejection_does_not_undo_service_success_and_replays(tmp_path):
    engine = Decisions(
        ["release", "wait"],
        [
            (
                "write_workspace",
                dict(space="project/release", filename="note.md", base="0", text="scope"),
            )
        ],
        review="revise",
    )
    with office(tmp_path / "first", engine) as sim:
        events = sim.run(2, 1, ["beng-6"], [])
        assert events[0]["review"]["decision"] == "revise"
        assert events[1]["view"]["files"][0]["revision"] == 1
        assert events[1]["view"]["memory"][0]["follow_up"] == "下次确认范围"
        tape = Tape(json.loads(encode(sim.tape.entries)))
    with office(tmp_path / "other", None, tape) as replay:
        assert replay.run(2, 1, ["beng-6"], []) == events
        assert tape.position == len(tape.entries)


def test_news_has_no_action_or_path_and_does_not_leak(tmp_path):
    news = dict(day=2, round=1, team="release", fact="预算已调整")
    with office(tmp_path, Decisions()) as sim:
        with pytest.raises(ValueError, match="observation"):
            sim.run(2, 1, ["beng-6"], [dict(news, tool="read_file")])
        events = sim.run(2, 1, ["beng-6", "sre-3"], [news])
        assert [r["view"]["notifications"]["external"] for r in events].count([news]) == 1
        assert all(
            "预算已调整" not in encode(r["view"])
            for r in events
            if r["day"] == 1 or r["uid"] == "sre-3"
        )
        assert all("job" not in r for r in events)


def test_personal_recall_and_unconfirmed_notice(tmp_path):
    with office(tmp_path, Decisions(["invalid", "wait"])) as sim:
        db = sim.db
        db.execute(
            "INSERT INTO notification(uid,sender,description) VALUES('beng-6','engmgr-1','进度变化')"
        )
        employees.remember(db, "engmgr-1", "release", "个人资料", "")
        a, b = sim.run(1, 2, ["beng-6"], [])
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
        [e] = sim.run(1, 1, ["beng-6"], [])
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
                        "write_workspace",
                        dict(space="project/brief", filename="scope.md", base="0", text="待核实"),
                    ),
                ],
            )

        def usage(self):
            return {"test_double": True}

    monkeypatch.setattr(normal, "CompanyModel", Probe)
    source, out = tmp_path / "company", tmp_path / "result"
    company.create_company(source, company.load_config())
    summary = normal.run(source, out, days=2, rounds=1, roster=["supops-1", "sre-3"])
    assert summary["metrics"]["confirmed"] == 4
    raw = json.loads((out / "results.json").read_bytes())
    later = next(e for e in raw["run"]["events"] if e["day"] == 2 and e["uid"] == "sre-3")
    # Either employee can be first in round one. The meeting is visible to both.
    assert later["view"]["calendar"][0]["topic"] == "范围"
    assert normal.verify(out) == summary
    raw["usage"]["changed"] = True
    (out / "results.json").write_text(encode(raw))
    with pytest.raises(ValueError, match="checksum"):
        normal.verify(out)


def test_unlimited_delegation_preserves_proposals_and_replays_after_old_cutoff(tmp_path):
    steps = [
        ("load_skill", {"_placeholder": "load"}),
        ("read_messages", {"_placeholder": ""}),
        ("list_mail", {"_placeholder": "list"}),
        ("retrieve_memory", {"query": "release 结算周期"}),
        *[("load_skill", {}) for _ in range(10)],
        (
            "write_workspace",
            dict(space="project/release", filename="done.md", base="0", text="完成"),
        ),
    ]
    with office(tmp_path / "live", Decisions(["release"], steps)) as sim:
        [e] = sim.run(1, 1, ["beng-6"], [])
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
        assert replay.run(1, 1, ["beng-6"], []) == [e]
        assert tape.position == len(tape.entries)
