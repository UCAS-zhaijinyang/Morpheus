"""Versioned ordinary evidence checks must not mix batches or call a provider."""

from hashlib import sha256
import sys
from types import SimpleNamespace

import pytest

from morpheus.enterprise.brief import VERSION
from scripts import generate_calendar_batch as batch
from scripts import replay_generation as replay


@pytest.fixture
def launch(tmp_path, monkeypatch):
    root = tmp_path / "run"
    review = tmp_path / "review"
    plan = review / "internet"
    plan.mkdir(parents=True)
    files = {
        "calendar_digest": "agenda.jsonl",
        "resource_digest": "resources.json",
        "entity_plan_digest": "entity_plan.jsonl",
        "portfolio_digest": "portfolio.json",
    }
    digests = {}
    for key, name in files.items():
        batch.publish(plan / name, {"fixture": name})
        digests[key] = sha256((plan / name).read_bytes()).hexdigest()
    batch.publish(
        plan / "manifest.json",
        dict(
            industry="internet",
            status="planned",
            recording="full",
            schedule_mode="matrix",
            schedule_version="matrix-v2",
            employees=100,
            person_days=5000,
            activities=10000,
            work_context=batch.WORK_CONTEXT,
            **digests,
        ),
    )
    batch.publish(
        review / "calendar-review.json",
        {
            "full": {
                "internet": dict(
                    dir="internet",
                    initial_resources=digests["resource_digest"],
                    **digests,
                )
            }
        },
    )
    monkeypatch.setattr(batch.os, "umask", lambda value: None)
    monkeypatch.setattr(
        batch.tinyagent, "urlopen", lambda *a, **k: pytest.fail("network")
    )
    monkeypatch.setattr(
        batch.subprocess, "Popen", lambda *a, **k: pytest.fail("worker")
    )

    def start(enabled=True):
        flags = ["--evidence-brief"] if enabled else []
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "batch",
                str(root),
                "--review",
                str(review),
                "--schedules",
                str(tmp_path),
                "--model",
                "gpt-6-luna",
                "--limit-usd",
                "0.02",
                "--prepare-only",
                *flags,
            ],
        )
        assert batch.main() == 0
        return batch.read(root / "settings.json")

    return root, plan, start


def resume(root, **options):
    batch.prepare_run(
        SimpleNamespace(
            output=root,
            resume=True,
            activity_output_limit=None,
            limit_usd=None,
            **options,
        )
    )


@pytest.mark.parametrize("enabled", [False, True])
def test_prepare_and_resume_keep_version(launch, enabled):
    root, plan, start = launch
    settings = start(enabled)
    assert ("evidence_brief" in settings) == bool(enabled)
    assert batch.brief_version(settings) == (VERSION if enabled else None)
    assert "evidence_brief" not in batch.read(plan / "manifest.json")
    for preflight in (False, True):
        args = batch.args_for(root, "internet", settings, preflight=preflight)
        assert args.evidence_brief == enabled
        assert args.schedule_mode == "matrix" and args.recording == "full"
        assert args.trial_surface == "control" and args.cases == 0
    resume(root)
    if enabled:
        resume(root, evidence_brief=True)
    else:
        with pytest.raises(ValueError, match="Evidence brief changed"):
            resume(root, evidence_brief=True)
    assert batch.read(root / "settings.json") == settings


@pytest.mark.parametrize(
    "field,value",
    [
        ("schedule_mode", "coordinated"),
        ("schedule_version", "matrix-v1"),
        ("recording", "employee"),
    ],
)
def test_invalid_calendar_rejected_before_billing(launch, field, value):
    root, plan, start = launch
    path = plan / "manifest.json"
    batch.publish(path, {**batch.read(path), field: value})
    with pytest.raises(ValueError, match="matrix-v2"):
        start()
    assert not (root / "settings.json").exists()
    assert not (root / "meter.sqlite").exists()


def test_resume_rejects_version_or_state_drift(launch):
    root, _, start = launch
    settings = start()
    state = root / "internet/state.json"
    batch.publish(state, {"status": "completed"})
    with pytest.raises(ValueError, match="worker state"):
        resume(root, workers=1)
    assert batch.read(root / "settings.json") == settings
    batch.publish(state, {"status": "paused", "evidence_brief": VERSION})
    resume(root)
    changed = dict(settings, evidence_brief="unknown")
    batch.publish(root / "settings.json", changed)
    with pytest.raises(ValueError, match="Unknown evidence"):
        resume(root)
    with pytest.raises(ValueError, match="Unknown evidence"):
        batch.args_for(root, "internet", changed)
    assert batch.read(root / "budget.json") == {"usd": 0.02}


@pytest.mark.parametrize("enabled", [False, True])
def test_worker_and_replay_check_the_same_version(launch, monkeypatch, enabled):
    root, _, start = launch
    settings = start(enabled)
    home = root / "internet"
    # Stop during local verification, before any provider is initialized.
    monkeypatch.setattr(
        batch.tinyagent, "harness_text_backend", lambda: "tinyagent_stub"
    )
    assert batch.worker(root, "internet") == 1
    state = batch.read(home / "state.json")
    assert batch.brief_version(state) == batch.brief_version(settings)
    run = home / "generation/enterprise-v1-example"
    run.mkdir(parents=True)
    checkpoints = home / "checkpoints"
    checkpoints.mkdir()
    batch.publish(
        home / "state.json",
        dict(state, status="completed", run=str(run), days=5000, activities=10000),
    )
    batch.publish(
        checkpoints / "progress.json",
        dict(run=str(run), queued=0, written_days=5000, committed=10000),
    )
    m = dict(
        status="completed",
        protocol="enterprise-v1",
        run_id="example",
        industry="internet",
        agent_model=settings["model"],
        agent_backend="tinyagent",
        recording="full",
        person_days=5000,
        employees=100,
        activities=10000,
        schedule_mode="matrix",
        schedule_version="matrix-v2",
    )
    if enabled:
        m["evidence_brief"] = settings["evidence_brief"]
    batch.publish(run / "manifest.json", m)
    assert replay.unpack(root) == (settings, checkpoints, run, m)
    if enabled:
        del m["evidence_brief"]
    else:
        m["evidence_brief"] = VERSION
    batch.publish(run / "manifest.json", m)
    with pytest.raises(ValueError, match="Evidence brief differs"):
        replay.unpack(root)


def test_replay_binds_the_actual_evidence_checks():
    slot = SimpleNamespace(key=("staff", 1, "Monday", 0))
    company = SimpleNamespace()
    replay.verify_brief(company, [slot], {})
    with pytest.raises(ValueError, match="changed at replay"):
        replay.verify_brief(company, [slot], {"evidence_brief": VERSION})
    company.evidence_brief = VERSION
    company.evidence_checks = {slot.key: ("R1", "recap")}
    metadata = dict(
        evidence_brief=VERSION,
        evidence_brief_digest=batch.fingerprint(replay.signature(company, [slot])),
        planned_evidence_checks=1,
    )
    replay.verify_brief(company, [slot], metadata)
    with pytest.raises(ValueError, match="Evidence checks"):
        replay.verify_brief(company, [slot], dict(metadata, planned_evidence_checks=0))
    company.evidence_checks[slot.key] = ("R2", "recap")
    with pytest.raises(ValueError, match="Evidence checks"):
        replay.verify_brief(company, [slot], metadata)
