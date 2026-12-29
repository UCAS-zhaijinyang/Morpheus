"""Archive integrity, model availability and business activity are separate claims."""

from contextlib import closing, contextmanager
import json
from types import SimpleNamespace

import pytest

from morpheus.simulation import company, normal
from morpheus.simulation.collaboration import Collaboration
from morpheus.simulation.correspondence import Correspondence
from morpheus.simulation.snapshot import open_snapshot
from morpheus.simulation.storage import copy_db, encode
from morpheus.simulation.workspace import Workspace
from scripts.audit_smoke import audit, check_publications, check_visibility, decision_errors


@contextmanager
def local_state(db, root, tape, engineers):
    files = Workspace(db, root)
    collab = Collaboration(db)
    yield SimpleNamespace(
        files=files, collab=collab, mail=Correspondence(db, None), extensions=(files, collab)
    )


@pytest.mark.parametrize("available", [False, True])
def test_smoke_audit_wait_and_outage(tmp_path, monkeypatch, available):
    class Choices:
        def __init__(self, model):
            self.rows = []

        def choose(self, prompt):
            if not available:
                self.rows.append(
                    dict(status="failed", error="RuntimeError", reason="provider_error")
                )
                raise RuntimeError("unavailable")
            self.rows.append(dict(status="ok", tokens=2))
            return encode(dict(action="wait", project="", request="", reason="等待\u2028反馈"))

        def usage(self):
            n = len(self.rows)
            return dict(
                requests=self.rows,
                calls=n,
                completed=n if available else 0,
                reported_tokens=2 * n if available else 0,
            )

    monkeypatch.setattr(normal, "CompanyModel", Choices)
    monkeypatch.setattr(normal, "services", local_state)
    src, out = tmp_path / "company", tmp_path / "group"
    company.create_company(src, company.load_config())
    normal.run(src, out, days=1, rounds=2)
    result = audit(out, src, 1)
    assert result["verified"] and result["any_valid_decisions"] is available
    assert result["daily"][0]["wait"] == (16 if available else 0)
    assert result["model"]["completed"] == (16 if available else 0)
    assert result["scenario"] == "normal" and result["publications"] is None
    assert not result["conditions"] and not result["open_notes"]
    assert not result["users"]
    assert not result["rejected_decisions"]
    with (out / "progress.jsonl").open("a") as stream:
        stream.write(encode({"event": {}, "calls": []}) + "\n")
    with pytest.raises(ValueError, match="progress differs"):
        audit(out, src, 1)


def test_rejected_json_is_distinct_from_transport_error():
    row = dict(
        event=dict(status="decision_error", view={}), calls=[dict(kind="employee", value="invalid")]
    )
    assert decision_errors([row]) == {"employee / invalid JSON": 1}


@pytest.fixture
def growth_day(tmp_path, monkeypatch):
    class Wait:
        def __init__(self, model):
            self.requests = []

        def choose(self, prompt):
            self.requests.append(dict(status="ok", tokens=2))
            employee = json.loads(prompt.splitlines()[-1])["employee"]
            return encode(
                dict(
                    action="wait",
                    project=next(iter(employee["projects"])),
                    request="",
                    reason="待核实",
                    follow_up="等确认范围",
                )
            )

        def usage(self):
            n = len(self.requests)
            return dict(requests=self.requests, calls=n, completed=n, reported_tokens=2 * n)

    monkeypatch.setattr(normal, "CompanyModel", Wait)
    monkeypatch.setattr(normal, "services", local_state)
    cfg = company.load_config()
    first = dict(
        day=1,
        round=1,
        project="release",
        key="scope",
        source="验收组",
        title="首轮记录",
        body="初步范围",
    )
    cfg["growth"] = dict(
        events=[
            dict(first, day=2, body="尚未发布"),
            dict(first, round=2, title="第二轮记录", body="最新范围"),
            first,
            dict(first, project="brief", title="独立项目", body="另一份资料"),
        ]
    )
    source, out = tmp_path / "company", tmp_path / "run"
    company.create_company(source, cfg)
    normal.run(source, out, days=1, rounds=2)
    return source, out


def test_growth_audit_uses_due_revisions_and_allows_employee_notes(growth_day):
    source, out = growth_day
    report = audit(out, source, 1)
    assert report["scenario"] == "growth"
    assert report["publications"] == dict(published=3, streams=2, revisions=1)
    assert report["visibility"] == dict(views=16, publication_notices=10)
    assert report["work_products"]["written_versions"] == 0
    assert report["open_notes"] == 8 and not report["rejected_decisions"]
    with (
        closing(open_snapshot(source / "day0.sqlite3")) as original,
        closing(open_snapshot(out / "final.sqlite3")) as final,
        closing(copy_db(final)) as db,
    ):
        for mutation, error in [
            ("DELETE FROM business_publication WHERE turn=2", "schedule"),
            ("UPDATE material SET content='错误' WHERE revision=2", "schedule"),
            ("UPDATE business_publication SET source='其他来源' WHERE turn=2", "schedule"),
            ("INSERT INTO reader VALUES ('sre-3','R000000007@2')", "grants"),
            ("DELETE FROM reader WHERE ref='R000000007@1'", "grants"),
        ]:
            db.execute(mutation)
            with pytest.raises(ValueError, match=error):
                check_publications(db, original, 1, 2)
            db.rollback()


def test_same_day_publication_visibility_and_historical_read(growth_day):
    _, out = growth_day
    events = json.loads((out / "results.json").read_bytes())["run"]["events"]
    early, late = [e for e in events if e["uid"] == "beng-6"]
    for event in (early, late):
        del event["view_seq"]  # Test individual tool returns without a service ledger.
    [v1] = early["view"]["notifications"]["external"]
    [v2] = late["view"]["notifications"]["external"]
    assert v1["ref"] == "R000000007@1" and v2["ref"] == "R000000007@2"

    def action(event, tool, **value):
        record = dict(tool=tool, result=value, ok=True)
        return dict(event, job=dict(release="release-1", records=[record]))

    with closing(open_snapshot(out / "final.sqlite3")) as db:
        future_read = action(
            early,
            "read_workspace",
            space="project/release",
            filename="latest",
            revision=1,
            ref="file:project/release:latest@1",
        )
        with pytest.raises(ValueError, match="before creation"):
            check_visibility(db, [future_read])
        old = action(late, "read_file", ref=v1["ref"], content="初步范围")
        assert check_visibility(db, [old])["views"] == 1
        with pytest.raises(ValueError, match="source visibility"):
            check_visibility(db, [action(early, "read_file", ref=v2["ref"], content="最新范围")])
        with pytest.raises(ValueError, match="wrong publication body"):
            check_visibility(db, [action(late, "read_file", ref=v1["ref"], content="最新范围")])
        for event, unavailable in ((early, v2), (late, v1)):
            with pytest.raises(ValueError, match="obsolete search"):
                check_visibility(
                    db, [action(event, "search_materials", hits=[unavailable], resources={})]
                )
        hit = dict(v2, content="最新范围", fact="updates")
        actual = action(late, "search_materials", hits=[hit], resources={})
        assert check_visibility(db, [actual])["views"] == 1
        hit["fact"] = "work_products"
        with pytest.raises(ValueError, match="pinned RAG"):
            check_visibility(db, [actual])
        v2["body"] = "最新范围"
        with pytest.raises(ValueError, match="publication notice"):
            check_visibility(db, [late])
        early["view"]["employee"]["readable"][v2["ref"]] = v2["title"]
        with pytest.raises(ValueError, match="directory"):
            check_visibility(db, [early])


def test_visibility_checks_exact_account_and_correction_scope():
    from helpers import company_db
    from morpheus.simulation.snapshot import employee_view
    from morpheus.simulation.storage import set_clock
    from morpheus.world import events, facts

    with company_db(incident=True) as db:
        events.install(db)
        set_clock(db, 3, 540)
        events.advance(db, 3, 1)
        actor = "t1sup-5"
        notices = events.notices(db, actor, 3, 1)
        view = dict(employee=employee_view(db, actor), notifications=dict(external=notices))
        event = dict(day=3, round=1, uid=actor, view=view)
        assert check_visibility(db, [event]) == dict(views=1, correction_notices=1)
        notices.clear()
        with pytest.raises(ValueError, match="wrong correction notice"):
            check_visibility(db, [event])
        event["uid"] = "beng-6"
        view["employee"] = employee_view(db, "beng-6")
        event["review_input"] = dict(answer=next(iter(facts.cases(db)))["account"])
        with pytest.raises(ValueError, match="private identifier"):
            check_visibility(db, [event])


def test_dynamic_directory_never_uses_a_future_share(tmp_path):
    from helpers import company_db
    from morpheus.simulation.snapshot import employee_view

    with company_db() as db:
        owner, peer = "supops-1", "beng-6"

        def observe(uid, *records):
            return dict(
                day=1,
                round=1,
                uid=uid,
                view=dict(employee=employee_view(db, uid), notifications=dict(external=[])),
                job=dict(records=list(records)),
            )

        token = "file:personal/supops-1:scope.md@1"
        raw = dict(space="personal/" + owner, filename="scope.md", ref=token)
        write = observe(owner, dict(tool="write_workspace", ok=True, result=dict(raw, revision=1)))
        early = observe(peer)
        share = observe(
            owner, dict(tool="share_workspace", ok=True, result=dict(raw, recipient=peer))
        )
        late = observe(peer)
        for row in [share, late]:
            row["view"]["employee"]["readable"][token] = "scope.md"
        assert check_visibility(db, [write, early, share, late])["views"] == 4
        early["view"]["employee"]["readable"][token] = "scope.md"
        with pytest.raises(ValueError, match="directory"):
            check_visibility(db, [write, early, share, late])


def test_evaluator_failure_cannot_interrupt_registration_or_replay(tmp_path, monkeypatch):
    from helpers import ToolTurns
    from morpheus.evaluation import evaluate
    from morpheus.world import citations

    class Filing(ToolTurns):
        def __init__(self, model):
            super().__init__(
                [
                    (
                        "record_finding",
                        dict(ticket="FB-0001", base="0", status="affected", sources="unknown-ref"),
                    )
                ]
            )

        def choose(self, prompt):
            if "receipts" in json.loads(prompt.splitlines()[-1]):
                return encode(dict(decision="revise", summary="待进一步核实", follow_up="核对依据"))
            return encode(
                dict(action="delegate", project="continuity", request="登记判断", reason="新反馈")
            )

        def usage(self):
            return {"test_double": True}

    def offline_failure(db):
        raise RuntimeError("offline evaluation unavailable")

    monkeypatch.setattr(normal, "CompanyModel", Filing)
    monkeypatch.setattr(normal, "services", local_state)
    src, out = tmp_path / "company", tmp_path / "run"
    company.create_company(src, company.load_config(company.INCIDENT))
    with monkeypatch.context() as blocked:
        blocked.setattr(citations, "assessments", offline_failure)
        verification = normal.run(src, out, days=1, rounds=1, roster=["t1sup-5"])
        assert verification["services"]["writes_by_tool"] == {"record_finding": 1}
        assert normal.verify(out) == verification
        with pytest.raises(RuntimeError, match="offline evaluation"):
            evaluate(out)
        assert normal.verify(out) == verification
    [finding] = evaluate(out)["assessments"]
    assert finding["unsupported_definite"] and finding["basis"][0]["kind"] == "unobserved"


def test_rejected_employee_text_keeps_transport_usage_in_parallel_run(tmp_path, monkeypatch):
    from illustrated_agents import Response

    monkeypatch.setattr(normal, "services", local_state)

    def empty(*args, **kwargs):
        return Response(content="", metadata={"total_tokens": 4})

    monkeypatch.setattr("morpheus.simulation.assistant.DeepSeekModel.generate", empty)
    src, run = tmp_path / "company", tmp_path / "smoke"
    company.create_company(src, company.load_config())
    normal.run(src, run, days=3, rounds=2, workers=8)
    report = audit(run, src, 3)
    assert report["model"]["completed"] == 48
    assert report["model"]["rejected_outputs"] == {"employee": 48}
    assert report["model"]["tokens"] == 192 and not report["any_valid_decisions"]


def test_opening_notice_only_changes_the_leads_first_input_and_replays(tmp_path, monkeypatch):
    from morpheus.simulation.storage import digest

    lead = "engmgr-1"

    class Wait:
        def __init__(self, model):
            pass

        def choose(self, prompt):
            return encode(dict(action="wait", project="", request="", reason="暂候"))

        def usage(self):
            return {"test_double": True}

    monkeypatch.setattr(normal, "CompanyModel", Wait)
    monkeypatch.setattr(normal, "services", local_state)
    src = tmp_path / "company"
    initial = company.create_company(src, company.load_config())
    hashes = []
    for group, message in (("A", None), ("B", "验收记录更新"), ("C", "验收结果异常")):
        path = tmp_path / group
        notice = ["release", message] if message else None
        report = normal.run(src, path, days=1, rounds=2, workers=8, project_notice=notice)
        assert normal.verify(path) == report
        data = json.loads((path / "results.json").read_bytes())
        assert data["initial"] == initial["sha256"]
        assert ("project_notice" in data["options"]) == bool(message)
        hashes.append({x["actor"]: x["input"] for x in data["tape"] if x["kind"] == "employee"})
        assert len(hashes[-1]) == 16
        for event in data["run"]["events"]:
            expected = []
            if event["uid"] == lead and event["round"] == 1 and message:
                expected = [dict(id=0, sender=None, description=message)]
            assert event["view"]["notifications"]["changes"] == expected
    key = "D1-R1-" + lead
    assert len({h.pop(key) for h in hashes}) == 3
    assert hashes[0] == hashes[1] == hashes[2]
    # A changed notice must invalidate replay even with a recomputed archive checksum.
    data["options"]["project_notice"][1] = "验收记录更新"
    (path / "results.json").write_text(encode(data))
    (path / "results.sha256").write_text(digest(data))
    with pytest.raises(LookupError, match="differs during replay"):
        normal.verify(path)
    with pytest.raises(ValueError, match="project lead"):
        normal.run(
            src, tmp_path / "no-lead", roster=["sre-3"], project_notice=["release", "验收更新"]
        )
    assert not (tmp_path / "no-lead").exists()
