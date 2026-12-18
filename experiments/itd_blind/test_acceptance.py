"""Synthetic regression tests for transport, audit coverage, and the formal-run gate."""

import json
from types import SimpleNamespace

import pytest

from . import acceptance as ac
from . import run
from .gateway import RETRY, WIRE, cache_key, envelope, parse_reply
from .public import METHODS, ORGS, compact, digest, write


def test_two_transports_preserve_one_observation_and_task():
    data = dict(notebook=[], prior_days=0, final_required=False, today="inert example")
    system = WIRE + "Use a single permitted query."
    glm, mini = ac.ALTERNATIVES
    plain = envelope(glm, system, data, 0)["messages"]
    other = envelope(mini, system, data, 0)["messages"]
    assert plain[0] == other[0] and plain[1]["content"] == compact(data)
    user = other[1]["content"]
    assert user.count(compact(data)) == 1 and user.count(system) == 1
    assert user.index(system) > user.index(compact(data)) and "0 through 0" in user
    assert RETRY in envelope(mini, system, data, 1)["messages"][1]["content"]
    assert cache_key(mini, "p", "s", data) != cache_key(glm, "p", "s", data)
    assert (
        "offsets"
        not in envelope(mini, system, dict(data, final_required=True), 0)["messages"][
            1
        ]["content"]
    )


def test_only_a_complete_json_object_can_reach_the_validator():
    obj = '{"cmd":"PEEK"}'
    assert parse_reply(obj) == parse_reply("```json\n" + obj + "\n```")
    for text in (
        "prefix " + obj,
        obj + obj,
        obj + " suffix",
        None,
        "{",
        "```\n" + obj + "\n```\nignored",
    ):
        with pytest.raises(ValueError):
            parse_reply(text)


def test_trace_rejects_mismatched_model_missing_or_duplicate_acceptance():
    row = dict(
        model="m",
        system="test system",
        backend="m",
        started_ms=1,
        elapsed_ms=10,
        http=200,
        valid=True,
        phase="indexed.sequential",
        hash="k",
        request_hash="x",
        attempt=0,
    )
    predictions = {("u", 0, "sequential"): {"queries": [[row["phase"], "k"]]}}
    assert ac.trace_checks(predictions, [row], [row], "m")["accepted"] == 1
    for requests in (
        [],
        [row, row],
        [dict(row, backend="other")],
        [dict(row, request_hash="y")],
    ):
        with pytest.raises(ValueError):
            ac.trace_checks(predictions, requests, [row], "m")
    with pytest.raises(ValueError, match="RLM"):
        ac.trace_checks(
            {("u", 0, "rlm"): {"queries": [["indexed.rlm", "k"]] * 5}}, [], [], "m"
        )


def test_coverage_rejects_incomplete_or_networked_checks(monkeypatch):
    monkeypatch.setattr(ac, "code_hash", lambda: "fixture")
    db = SimpleNamespace(meta={"database": "db", "counts": {"days": 5000}})
    population = dict.fromkeys(ORGS, db)
    scenario = dict(
        public_hash="db", source=db.meta["counts"], counts=dict.fromkeys(METHODS, 5000)
    )
    report = dict(
        kind="offline interface validation only",
        code="fixture",
        protocol=ac.PROTOCOL,
        scenarios=dict.fromkeys(ORGS, scenario),
        provider_calls=0,
    )
    ac.check_audit(report, population)
    for invalid in (
        dict(report, provider_calls=1),
        dict(report, code="older"),
        dict(report, scenarios={}),
    ):
        with pytest.raises(ValueError):
            ac.check_audit(invalid, population)
    scenario["counts"]["rlm"] -= 1
    with pytest.raises(ValueError):
        ac.check_audit(report, population)


def test_release_binds_sources_pilots_and_internal_endpoint(monkeypatch, tmp_path):
    monkeypatch.setattr(ac, "OUT", tmp_path)
    monkeypatch.setattr(ac, "Corpus", lambda org: None)
    monkeypatch.setattr(ac, "code_hash", lambda: "fixture")
    monkeypatch.setattr(ac, "check_audit", lambda report, corpora: None)
    monkeypatch.setattr(ac, "spec", lambda corpora: dict(code="fixture", threshold=0.5))
    write(tmp_path / "behavior_v6_check.json", {})
    src = tmp_path / "pilot" / "test" / "evidence.json"
    src.parent.mkdir(parents=True)
    write(src, {"observations": 1})
    info = dict(
        decisions=6,
        verified_code="fixture",
        artifacts={"pilot/test/evidence.json": ac.file_hash(src)},
    )
    monkeypatch.setattr(ac, "inspect_org", lambda folder, db, model: info)
    glm, mini = ac.ALTERNATIVES
    with pytest.raises(ValueError, match="external"):
        ac.verify_release(glm)
    with pytest.raises(ValueError, match="independent"):
        ac.freeze(["same", "same"])
    path = ac.freeze(["glm", "minimax"])
    assert ac.verify_release(mini) == path
    with pytest.raises(ValueError, match="internal"):
        ac.verify_release(ac.PRIMARY)
    ac.freeze(["primary"], True)
    assert ac.verify_release(ac.PRIMARY) == ac.location(True)
    write(src, {"observations": 2})
    with pytest.raises(ValueError, match="pilot evidence"):
        ac.verify_release(glm)
    write(src, {"observations": 1})
    monkeypatch.setattr(ac, "spec", lambda corpora: dict(code="fixture", threshold=0.4))
    with pytest.raises(ValueError, match="configuration"):
        ac.verify_release(glm)
    assert json.loads(path.read_text())["audit"] == digest({})


def test_formal_inference_checks_release_before_opening_a_gateway(
    monkeypatch, tmp_path
):
    import sys

    monkeypatch.setattr(run, "OUT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["run", "formal", "--model", ac.ALTERNATIVES[0]])

    def refuse(model):
        raise ValueError("no matching release")

    monkeypatch.setattr(ac, "verify_release", refuse)
    monkeypatch.setattr(
        run, "Gateway", lambda *a, **k: pytest.fail("opened a connection")
    )
    with pytest.raises(ValueError, match="matching release"):
        run.main()
    assert not (tmp_path / "formal").exists()


def test_last_retry_displays_only_available_days_and_forces_rlm_verdict():
    from .evidence import EvidenceInvestigation
    from .test_blind import corpus

    db = corpus()
    agent = EvidenceInvestigation(db, db.window("u-1", 0))
    system, data = agent.messages()
    before = compact(data)
    model = ac.ALTERNATIVES[1]
    retry = envelope(model, WIRE + system, data, 2)["messages"]
    assert all("1=yesterday" not in m["content"] for m in retry)
    assert "FIRST WORKDAY" in retry[-1]["content"]
    assert compact(data) == before
    assert not agent.valid_request({"tool": "get_employee_schedule", "offset": 1})
    assert agent.valid_request({"tool": "get_employee_schedule"})
    other = EvidenceInvestigation(db, db.window("u-1", 1))
    sysmsg, evidence = other.messages()
    assert (
        "FIRST WORKDAY"
        not in envelope(model, WIRE + sysmsg, evidence, 2)["messages"][-1]["content"]
    )
    forced = envelope(
        model, WIRE + "navigation", dict(commands=[{}] * 3, final_required=True), 0
    )
    assert "No navigation command" in forced["messages"][1]["content"]


def test_resume_does_not_resend_rejected_payloads(tmp_path, monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock
    from .gateway import Gateway

    model = ac.ALTERNATIVES[1]
    monkeypatch.setenv("MODELFLARE_API_KEY", "fixture")
    monkeypatch.setenv("MODELFLARE_BASE_URL", "https://modelflare.dev")
    log = tmp_path / "requests.jsonl"
    rows = [
        dict(
            http=200,
            valid=False,
            request_hash=digest(envelope(model, WIRE + "system", {}, i)),
        )
        for i in range(3)
    ]
    log.write_text("".join(compact(r) + "\n" for r in rows))

    async def check():
        g = Gateway(tmp_path, model)
        try:
            g.http.post = AsyncMock()
            with pytest.raises(RuntimeError, match="no valid"):
                await g.request("phase", "system", {}, lambda _: True, [])
            g.http.post.assert_not_called()
        finally:
            await g.http.aclose()

    asyncio.run(check())


@pytest.mark.parametrize("model", ac.ALTERNATIVES)
@pytest.mark.parametrize("kind", ("third_party", "direct", "abstain"))
def test_source_controls_round_trip(model, kind, tmp_path, monkeypatch):
    """Scripted positive and negative controls for branches the live pilot may not exercise."""
    import asyncio
    import httpx
    from .test_evidence import fixture, verdict, HISTORY
    from .evidence import EvidenceInvestigation
    from .gateway import Gateway
    from .run import Replay
    from .score import source_metrics

    db, window = fixture()
    end = {
        "third_party": verdict(),
        "direct": verdict(ref="1.1", editor="u-1", edit=None),
        "abstain": dict(verdict(), candidates=[]),
    }[kind]
    answers = iter([{"cmd": "QUERY", "requests": [HISTORY]}, end])

    def respond(req):
        assert json.loads(req.content)["model"] == model
        return httpx.Response(
            200,
            json={
                "model": model,
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": compact(next(answers))},
                    }
                ],
                "usage": {"total_tokens": 10},
            },
        )

    monkeypatch.setenv("MODELFLARE_API_KEY", "fixture")
    monkeypatch.setenv("MODELFLARE_BASE_URL", "https://modelflare.dev")
    client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: client(transport=httpx.MockTransport(respond), **kw),
    )

    async def exercise():
        g = Gateway(tmp_path, model)
        try:
            original = await EvidenceInvestigation(db, window).run(g)
        finally:
            await g.http.aclose()
        assert original == await EvidenceInvestigation(db, window).run(
            Replay(tmp_path, model)
        )
        assert (
            original["candidates"] == end["candidates"]
            and len(original["queries"]) == 2
        )
        truth = "u-1" if kind == "direct" else "user-2"
        row = dict(
            gold=1,
            author=truth,
            ranked=[c["employee"] for c in original["candidates"]],
            pred=False,
        )
        stats = source_metrics([row])
        assert stats["top1"] == float(kind != "abstain")
        assert stats["joint_top1"] == 0 and stats["abstained"] == int(kind == "abstain")

    asyncio.run(exercise())
