"""Meeting overhead belongs in total costs, never in ordinary business output."""

from contextlib import closing

import pytest
from helpers import company_db
from illustrated_agents import Response
from test_smoke_audit import local_state

from morpheus.simulation import company, normal, runtime
from morpheus.simulation.snapshot import open_snapshot
from morpheus.simulation.storage import encode
from scripts.audit_branches import _prefix
from scripts.audit_smoke import _check_review, audit, coordination

TEAM = ["engmgr-1", "beng-6", "pleng-3"]


def test_mini_smoke_audits_meeting_separately(tmp_path, monkeypatch):
    def answer(*args, response_format, **kwargs):
        if response_format["json_schema"]["name"] == "meeting":
            reply = dict(text="暂无新进展")
        else:
            reply = dict(
                action="wait", project="", request="", reason="等反馈", review=False, follow_up=None
            )
        return Response(
            content=encode(reply), metadata={"total_tokens": 2, "backend": "gpt-6-luna"}
        )

    monkeypatch.setattr(normal, "services", local_state)
    monkeypatch.setattr("morpheus.simulation.assistant.DeepSeekModel.generate", answer)
    src, run = tmp_path / "company", tmp_path / "run"
    company.create_company(src, company.load_config(company.ENTERPRISE))
    normal.run(src, run, days=3, roster=TEAM, coordination="business")
    for wrong in (None, TEAM[:2], [*TEAM, TEAM[0]], [*TEAM[:2], "sre-3"]):
        with pytest.raises(ValueError, match="roster"):
            audit(run, src, 3, employees_expected=wrong)
    report = audit(run, src, 3, employees_expected=TEAM[::-1])
    assert report["verified"] and report["model"]["requests"] == 25
    assert report["all_tool_calls"] == report["services"]["operations"] == 1
    assert not report["confirmed_by_tool"] and not report["users"]
    assert not report["work_products"]["written_versions"]
    for day in report["daily"]:
        assert day["opportunities"] == day["wait"] == 6
        assert day["delegated"] == day["calls"] == day["confirmed_writes"] == 0
    extra = report["coordination"]
    assert extra["attempts_by_stage"] == {"prepare": 3, "reply": 3, "minutes": 1}
    assert extra["model_calls"] == 7 and extra["model_tokens"] == 14
    assert extra["meetings"]["status"] == {"held": 1}
    assert extra["tool_calls"] == extra["confirmed_writes"] == 1
    assert not extra["requests"]["created"]

    data = normal.read_report(run)
    with closing(open_snapshot(run / "final.sqlite3")) as db:
        assert coordination(db, data, after=3)["coordination"]["model_calls"] == 0
        session = next(e for e in data["run"]["events"] if e.get("kind") == "meeting")
        session["contributions"].pop(0)
        with pytest.raises(ValueError, match="contributions"):
            coordination(db, data)


def test_only_one_coordination_change_may_follow_a_snapshot():
    anchor = dict(day=3)
    parent = dict(
        initial="source",
        options=dict(days=3, coordination=[[1, "off"]]),
        run=dict(events=[]),
        tape=[],
        usage=dict(test_double=True),
        timings=dict(model=[], employees=[], tools=[]),
    )
    child = dict(
        parent, history=[anchor], options=dict(days=6, coordination=[[1, "off"], [4, "review"]])
    )
    assert _prefix(parent, child, anchor) == (3, [])
    for changes in (
        [],
        [[1, "business"]],
        [[1, "off"], [5, "review"]],
        [[1, "off"], [4, "review"], [6, "off"]],
    ):
        child["options"]["coordination"] = changes
        with pytest.raises(ValueError, match="coordination"):
            _prefix(parent, child, anchor)


def test_review_requires_recent_own_project_evidence_and_independent_grants():
    lead, author, reviewer = TEAM
    proposal = dict(
        uid=author,
        stage="prepare",
        text="核验后再复用",
        proposal=dict(
            component="Memory", basis=2, problem="缺少交接核验经验", change="增加提交版本检查"
        ),
    )
    opinion = dict(
        uid=reviewer,
        stage="reply",
        text="建议保留",
        opinion=dict(author=author, decision="accept", rationale="适用于项目交接"),
    )
    event = dict(
        day=3, minute=600, team="release", mode="review", contributions=[proposal, opinion]
    )
    with company_db() as db:
        runtime.initialize(db, False, False)
        db.executemany(
            "INSERT INTO experience(uid,team,day,minute,facts) VALUES(?,?,?,?,?)",
            [(author, "release", day, minute, "{}") for day in (1, 2) for minute in (540, 750)]
            + [
                (lead, "release", 3, 540, "{}"),
                (author, "brief", 3, 540, "{}"),
                (author, "release", 3, 540, None),
                (author, "release", 3, 750, "{}"),
            ],
        )
        _check_review(db, event)
        suggestion = proposal["proposal"]
        previous = suggestion.pop("change")
        with pytest.raises(ValueError, match="proposal basis"):
            _check_review(db, event)
        suggestion["change"] = previous
        for invalid in (1, 5, 6, 7, 8):
            proposal["proposal"]["basis"] = invalid
            with pytest.raises(ValueError, match="proposal basis"):
                _check_review(db, event)
        proposal["proposal"]["basis"] = 2
        opinion["uid"] = lead
        with pytest.raises(ValueError, match="unauthorized"):
            _check_review(db, event)
        db.execute("INSERT INTO publisher VALUES (?, 'Memory')", (author,))
        opinion["uid"] = author
        with pytest.raises(ValueError, match="unauthorized"):
            _check_review(db, event)


def test_provider_route_and_served_model_must_both_match():
    from morpheus.simulation.checkpoint import check_backend

    request = dict(status="ok", backend="gpt-6.1-terra")
    usage = dict(
        identity=dict(agent_model="gpt-6-luna", agent_provider="modelflare"), requests=[request]
    )
    with pytest.raises(ValueError, match="reported model"):
        check_backend(usage, "gpt-6-luna")
    with pytest.raises(ValueError, match="configured model"):
        check_backend(usage, "gpt-6.1-terra")
    request.update(status="failed", reason="wrong_model")
    check_backend(usage, "gpt-6-luna")
    request.update(status="ok", backend="gpt-6-luna")
    check_backend(usage, "gpt-6-luna")
