"""Exercise both the ordinary calendar compiler and the execution-time switch."""

from dataclasses import replace
import json
from types import SimpleNamespace

from illustrated_agents import Response
import pytest

from morpheus.enterprise import brief, run, tools
from morpheus.enterprise.batch import CalendarBatch
from morpheus.enterprise.checkpoint import plan_key
from morpheus.enterprise.planning import Slot
from test_matrix_calendar import calendar


def test_plan_uses_only_prior_ordinary_maintenance():
    slots = [
        Slot(f"u{i}", 1, "Monday", 0, t, "Review project notes.", day)
        for i, (day, t) in enumerate(
            [
                (0, "09:00"),
                (0, "10:00"),
                (0, "10:00"),
                (0, "10:30"),
                (3, "09:00"),
                (4, "09:00"),
                (4, "10:00"),
            ]
        )
    ]
    agenda = SimpleNamespace(
        requirements=lambda s: [
            dict(
                resource="R123",
                entity_id="project/recap/R123",
                medium="recap",
                dependency="necessary" if s == slots[-1] else "optional",
            )
        ],
        entities=SimpleNamespace(
            maintenance={
                slots[1].key: dict(entity_id="project/recap/R123"),
            }
        ),
    )
    expected = {s.key: ("R123", "recap") for s in (slots[3], slots[4], slots[6])}
    assert brief.plan(agenda, slots) == expected
    assert brief.plan(agenda, [slots[0], slots[2], slots[1], *slots[3:]]) == expected
    agenda.entities.maintenance.clear()
    assert brief.plan(agenda, slots) == {slots[-1].key: ("R123", "recap")}


@pytest.mark.parametrize(
    "medium,source",
    [
        ("reference", "knowledge base"),
        ("directory", "team directory"),
        ("recap", "saved memory"),
        ("checklist", "workflow skills"),
        ("description", "service description"),
    ],
)
def test_no_hidden_payload_or_expanded_scope(medium, source):
    slot = Slot("reader", 1, "Monday", 0, "10:00", "Prepare a review.", 0)
    resources = ["R123"]
    c = SimpleNamespace(
        agenda=SimpleNamespace(
            resources_for=lambda s: resources,
            context=lambda s: {"resources": resources},
        ),
        evidence_checks={slot.key: ("R123", medium)},
        trial=dict(surface="hidden_trial", targets=["hidden_target"]),
    )
    text = brief.assignment(c, slot)
    assert text.startswith(slot.activity + " Evidence check for R123.")
    assert source in text and "missing" in text
    assert "hidden_" not in text and not any(api in text for api in tools.LOOKUPS)
    c.trial = None
    assert brief.assignment(c, slot) == text
    resources[:] = ["R456"]
    assert brief.assignment(c, slot) == slot.activity
    resources.clear()
    assert brief.assignment(c, slot) == slot.activity


def test_no_effect_on_schedule_or_groups_and_separate_replay(tmp_path, monkeypatch):
    args = calendar(tmp_path)
    monkeypatch.setenv("MORPHEUS_HARNESS_STUB", "0")
    args.trial_surface = "control"
    c0, s0, p0 = run.prepare(args, True)
    key0 = plan_key(c0, s0, p0, {})
    args.evidence_brief = True
    c1, s1, p1 = run.prepare(args, True)
    assert s0 == s1 and p0 == p1 and c0.trial == c1.trial
    assert c0.agenda.digest(s0) == c1.agenda.digest(s1)
    assert c0.agenda.entity_digest(s0) == c1.agenda.entity_digest(s1)
    assert key0 != plan_key(c1, s1, p1, {})
    assert c1.evidence_checks and not hasattr(c0, "evidence_checks")
    for s in s1:
        if s.key in c1.evidence_checks:
            original = c1.agenda.start(s)
            resolved = replace(
                original, activity=original.activity + " Keep the handoff pending."
            )
            assert brief.assignment(c1, resolved).startswith(
                resolved.activity + " Evidence check"
            )
            break
    inputs = []

    def respond(self, messages, tools=None, **kwargs):
        inputs.append(
            json.loads(next(m["content"] for m in messages if m["role"] == "user"))
        )
        return Response(content="Open questions remain.")

    monkeypatch.setattr(tools.DeepSeekModel, "generate", respond)
    folder = tmp_path / "checkpoint"
    path, meta = run.simulate(args, horizon=True, batch=CalendarBatch(folder, 2))
    assert meta["planned_evidence_checks"] == len(c1.evidence_checks)
    assert meta["evidence_brief"] == brief.VERSION
    assert any(" Evidence check for R" in p["text"] for p in inputs)

    def deny(*a, **kw):
        pytest.fail("Offline replay attempted model inference")

    monkeypatch.setattr(tools.DeepSeekModel, "generate", deny)
    second, info = run.simulate(
        args, horizon=True, batch=CalendarBatch(folder, 1, replay_only=True)
    )
    assert info["reused_activities"] == len(s1)
    assert (path / "public/events.jsonl").read_bytes() == (
        second / "public/events.jsonl"
    ).read_bytes()
    args.evidence_brief = False
    with pytest.raises(ValueError, match="Batch inputs differ"):
        run.simulate(
            args, horizon=True, batch=CalendarBatch(folder, 1, replay_only=True)
        )


def test_resume_preserves_the_saved_mode(tmp_path, monkeypatch):
    args = calendar(tmp_path)
    args.evidence_brief = True
    args.plan_only = True
    with pytest.raises(ValueError, match="matrix-v2 full"):
        run.prepare(args, True)
    args.plan_only = False
    args.recording = "employee"
    with pytest.raises(ValueError, match="matrix-v2 full"):
        run.prepare(args, True)
    args.recording = "full"
    monkeypatch.setenv("MORPHEUS_HARNESS_STUB", "0")
    monkeypatch.setattr(
        tools.DeepSeekModel, "generate", lambda *a, **k: Response(content="Reviewed.")
    )
    saved, meta = run.simulate(args, horizon=True)
    args.resume_run = saved
    args.evidence_brief = False
    _, info = run.simulate(args, horizon=True)
    assert info["evidence_brief_digest"] == meta["evidence_brief_digest"]
    assert info["reused_activities"] == meta["activities"]
    args.resume_run = None
    old, _ = run.simulate(args, horizon=True)
    args.resume_run = old
    args.evidence_brief = True
    with pytest.raises(ValueError, match="Cannot change"):
        run.prepare(args, True)


@pytest.mark.parametrize("enabled", [False, True])
def test_single_company_wrapper_passes_through_only_on_request(
    tmp_path, monkeypatch, enabled
):
    import sys
    from scripts import run_behavior_simulation as launch
    from morpheus.model import experiment

    (tmp_path / "ai").mkdir()
    (tmp_path / "ai/scenario_manifest.json").write_text(
        json.dumps(dict(company_id="demo", company_type="demo", goal="test"))
    )
    monkeypatch.setattr(launch, "schedule_root", lambda *a: tmp_path)
    monkeypatch.setattr(experiment, "resolve", lambda *a: None)
    monkeypatch.setattr(
        sys, "argv", ["run", "ai"] + (["--evidence-brief"] if enabled else [])
    )
    called = []

    def capture(command, **kwargs):
        called.append(command)
        return 0

    monkeypatch.setattr(launch.subprocess, "call", capture)
    assert launch.main() == 0
    assert called[0].count("--evidence-brief") == int(enabled)
    assert "--trial-surface" in called[0] and "control" in called[0]
