"""Offline admission tests. All runs and publications live below pytest's tmp_path."""

import json
from pathlib import Path

import pytest

from . import dataset, public, publish_native as publisher


def _manifests(org):
    """A compact file-format fixture, independent of any archived release."""
    days = dict(
        run_id=f"run_{org}",
        recording="full",
        view="provenance",
        person_days=5000,
        complete_person_days=5000,
        missing_person_days=0,
        unknown_person_days=0,
        activities=5000,
        generation_protocol="activity-actions-v3",
        revision_model="scheduled-v2",
        clock_model="public-events-v1",
        sha256="b" * 64,
    )
    source = dict(
        run_id=days["run_id"],
        organization_id=f"company_{org}",
        status="completed",
        recording="full",
        execution_chain="employee_agent",
        agent_backend="tinyagent",
        agent_model="test-model",
        agent_provider="test-provider",
        agent_reasoning_effort="low",
        generation_protocol="activity-actions-v3",
        revision_model="scheduled-v2",
        clock_model="public-events-v1",
        events=5000,
        missing_days=0,
        missing_employee_days=[],
        employees=[f"u-{i}" for i in range(100)],
        person_day_dataset=days,
        calendar=[dict(week=w, date=d) for w in range(1, 11) for d in public.WEEK],
    )
    return source, days


def _save(run, source, days):
    (run / "person_day_dataset").mkdir(parents=True, exist_ok=True)
    public.write(run / "manifest.json", source)
    public.write(run / "person_day_dataset/person_day_manifest.json", days)


@pytest.mark.parametrize(
    "where,key,bad",
    [
        ("run", "agent_backend", "tinyagent_stub"),
        ("run", "agent_backend", "tinyagent_class_replay"),
        ("run", "agent_backend", "symbolic"),
        ("run", "agent_backend", "archived_tinyagent"),
        ("run", "decision_batch", {"classes": 5}),
        ("run", "recording", "employee"),
        ("run", "agent_model", None),
        ("run", "agent_provider", " "),
        ("run", "status", "running"),
        ("run", "status", "failed"),
        ("run", "missing_days", 1),
        ("run", "missing_employee_days", [{"employee_id": "u-5"}]),
        ("run", "events", 5001),
        ("run", "employees", ["x"] * 100),
        ("run", "calendar", [{"week": 1, "date": "Monday"}] * 50),
        ("run", "generation_protocol", "morpheus.historical-actions.v3"),
        ("run", "migration", {"historical": True}),
        ("run", "clock_model", "legacy"),
        ("run", "revision_model", "inferred-v1"),
        ("days", "migration_protocol", "morpheus.historical-actions.v3"),
        ("days", "model_inference", False),
        ("days", "target_protocol", "activity-actions-v3"),
        ("days", "run_id", "foreign"),
        ("days", "clock_model", "legacy"),
        ("days", "generation_protocol", "previous"),
        ("days", "revision_model", "inferred-v1"),
        ("days", "recording", "employee"),
        ("days", "view", "agent"),
        ("days", "sha256", "invalid"),
        ("days", "person_days", 5001),
        ("days", "complete_person_days", 4999),
        ("days", "unknown_person_days", 1),
        ("days", "missing_person_days", 1),
    ],
)
def test_admission_rejects_incomplete_or_mixed_sources(tmp_path, where, key, bad):
    source, days = _manifests("internet")
    (source if where == "run" else days)[key] = bad
    _save(tmp_path, source, days)
    with pytest.raises(ValueError):
        publisher.inspect_run(tmp_path)


def test_clock_version_and_embedded_day_manifest_are_required(tmp_path):
    source, days = _manifests("internet")
    _save(tmp_path, source, days)
    assert publisher.inspect_run(tmp_path) == source
    _save(tmp_path, source, dict(days, sha256="a" * 64))
    with pytest.raises(ValueError, match="unbound"):
        publisher.inspect_run(tmp_path)
    for key in ("clock_model", "generation_protocol", "revision_model"):
        for manifest in (source, days):
            version = manifest.pop(key)
            _save(tmp_path, source, days)
            with pytest.raises(ValueError, match=key):
                publisher.inspect_run(tmp_path)
            manifest[key] = version


def test_native_clock_manifest_and_resume_compatibility(tmp_path, monkeypatch):
    # Real native generator and both aggregation paths. The stub cannot be published.
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "src"))
    from morpheus.recording.stream_days import publish_days
    from morpheus.simulation import walk

    monkeypatch.setenv("MORPHEUS_HARNESS_STUB", "1")
    monkeypatch.setenv("MORPHEUS_FILE_ROOT", str(tmp_path / "files"))
    monkeypatch.setattr(walk.config, "work_days", ("Monday",))
    profile = tmp_path / "profiles"
    profile.mkdir()
    public.write(profile / "u.jsonc", {"id": "u"})
    week = tmp_path / "schedules/week_1"
    week.mkdir(parents=True)
    public.write(
        week / "u_week_1_Monday.json",
        [{"Time": "10:00", "Activity": "Review the notes"}],
    )
    common = [
        "--profile-dir",
        str(profile),
        "--schedule-dir",
        str(week.parent),
        "--output-dir",
        str(tmp_path / "runs"),
        "--weeks",
        "1",
        "--workers",
        "1",
        "--recording",
        "full",
        "--agent-backend",
        "tinyagent",
        "--decision-batch",
        "activity",
    ]

    def generate(*args):
        cli = walk.build_parser(horizon=True).parse_args([*common, *args])
        return walk.run_schedules(cli, horizon=True)

    run, source = generate()
    assert (
        source["agent_backend"] == "tinyagent_stub" and "decision_batch" not in source
    )
    path = run / "manifest.json"
    days = json.loads((run / "person_day_dataset/person_day_manifest.json").read_text())
    assert source["person_day_dataset"] == days
    stream = publish_days(run, source, tmp_path / "stream", "provenance")
    for manifest in (source, days, stream):
        assert manifest["clock_model"] == "public-events-v1"
        assert manifest["generation_protocol"] == "activity-actions-v3"
        assert manifest["revision_model"] == "scheduled-v2"
    with pytest.raises(ValueError, match="non-stub"):
        publisher.inspect_run(run)
    _, current = generate("--resume-run", run.name)
    assert current["resumed_complete_employees"] == 1
    for version in (None, "legacy"):
        old = dict(current)
        if version is None:
            del old["clock_model"]
        else:
            old["clock_model"] = version
        public.write(path, old)
        for flag, value in (("--resume-run", run.name), ("--previous-run", str(run))):
            with pytest.raises(ValueError, match="clock model"):
                generate(flag, value)
            assert json.loads(path.read_text()) == old


@pytest.fixture
def runs(tmp_path, monkeypatch):
    monkeypatch.setattr(public, "ROOT", tmp_path)
    monkeypatch.setattr(public, "roles", lambda org: [])
    paths = {}
    for org in public.ORGS:
        source, days = _manifests(org)
        scenario = tmp_path / "experiment_schedules" / org
        scenario.mkdir(parents=True)
        public.write(
            scenario / "scenario_manifest.json",
            {"company_id": source["organization_id"]},
        )
        paths[org] = tmp_path / "runs" / org
        _save(paths[org], source, days)
    return paths


@pytest.mark.parametrize(
    "key,bad",
    [
        ("organization_id", "company_finance"),
        ("agent_provider", "other"),
        ("agent_model", "other"),
        ("agent_reasoning_effort", "high"),
    ],
)
def test_reject_mixing_scenes_before_export(runs, key, bad):
    source, days = _manifests("internet")
    source[key] = bad
    _save(runs["internet"], source, days)
    with pytest.raises(ValueError, match="organization|mixed generation"):
        publisher.publish(runs)
    with pytest.raises(ValueError, match="repeated run"):
        publisher.publish(dict(runs, internet=runs["finance"]))


def _populate_days(runs):
    # Minimal synthetic contracts let the real exporter check coverage and SHA
    # without touching any archived corpus or making a generation request.
    for org, run in runs.items():
        source, days = _manifests(org)
        path = run / "person_day_dataset/person_day.jsonl"
        with path.open("w") as out:
            for user in source["employees"]:
                for date in source["calendar"]:
                    row = {
                        **date,
                        "source_run_id": days["run_id"],
                        "employee_id": user,
                        "person_day_id": f"{user}/week_{date['week']}/{date['date']}",
                        "status": "complete",
                        "activities": [
                            {
                                "sim_time": "10:00",
                                "activity": "Read notes",
                                "observations": {"events": []},
                            }
                        ],
                    }
                    print(public.compact(row), file=out)
        days["sha256"] = public.file_hash(path)
        _save(run, source, days)


def test_scratch_publication_hashes_15000_days_and_restores_exporter(runs, tmp_path):
    _populate_days(runs)
    target = tmp_path / "output/morpheus/native-v3"
    previous = public.BUNDLE
    first = runs["internet"] / "person_day_dataset/person_day.jsonl"
    original = first.read_bytes()
    first.write_bytes(original.replace(b"Read notes", b"Read logs", 1))
    with pytest.raises(ValueError, match="source integrity"):
        publisher.publish(runs)
    assert not target.exists() and public.BUNDLE == previous
    first.write_bytes(original)
    assert publisher.publish(runs) == target and public.BUNDLE == previous
    release = json.loads((target / "release.json").read_text())
    for org in public.ORGS:
        stats = json.loads((target / "public" / f"{org}.json").read_text())
        assert stats["counts"]["days"] == 5000
        assert release[org]["sha256"] == stats["source"]
        assert release[org]["clock_model"] == "public-events-v1"
    with pytest.raises(FileExistsError):
        publisher.publish(runs)


def _add_journal(run):
    source = json.loads((run / "manifest.json").read_text())
    base = dict(
        organization=source["organization_id"],
        week=2,
        date="Monday",
        department="Operations",
    )
    rows = [
        dict(base, event="review_signed", card_id="card-1", time="10:00"),
        dict(base, event="review_opened", card_id="card-1", time="09:30"),
        dict(base, event="duty_started", desk="tray-B", time="09:50"),
        dict(base, event="duty_ended", desk="tray-B", time="12:00"),
        dict(
            base,
            event="review_opened",
            card_id="card-2",
            time="09:10",
            department="Legal",
        ),
    ]
    journal = run / publisher.business_events.NAME
    journal.write_text("".join(public.compact(e) + "\n" for e in rows))
    calendar = [(d["week"], d["date"]) for d in source["calendar"]]
    _, source["business_events"] = publisher.business_events.snapshot(
        journal, calendar, source["organization_id"]
    )
    assignments = {
        u: {str(d): "Operations" for d in range(50)} for u in source["employees"]
    }
    assignments["u-2"]["5"] = None
    assignments["u-3"]["5"] = "Legal"
    source["business_departments"] = assignments
    public.write(run / "manifest.json", source)
    return source


@pytest.fixture
def operations_release(runs, monkeypatch):
    _populate_days(runs)
    _add_journal(runs["internet"])
    roles = [
        dict(abbr="u", department="Operations"),
        dict(abbr="legal", department="Legal"),
    ]
    monkeypatch.setattr(public, "roles", lambda org: roles)
    root = publisher.publish(runs)
    monkeypatch.setattr(dataset, "DATASET", "native-v3")
    monkeypatch.setattr(dataset, "BUNDLE", root)
    monkeypatch.setattr(dataset, "DATABASES", root / "public")
    return root


def test_native_window_exposes_only_earlier_agreed_business_events(operations_release):
    db = dataset.Corpus("internet")
    try:
        days = db.window("u-1", 6)
        assert [d["day"] for d in days] == list(range(7))
        assert [d["day"] for d in days if "business_events" in d["tasks"][0]] == [5]
        observed = days[5]["tasks"][0]["business_events"]
        assert observed == [
            dict(
                department="Operations",
                time="09:30",
                event="review_opened",
                card_id="card-1",
            ),
            dict(
                department="Operations",
                time="09:50",
                event="duty_started",
                desk="tray-B",
            ),
        ]
        # A missing membership and a contradiction with the roster both mean unknown.
        for user in ("u-2", "u-3"):
            assert "business_events" not in db.window(user, 5)[-1]["tasks"][0]
        observed.clear()
        assert len(db.window("u-1", 5)[-1]["tasks"][0]["business_events"]) == 2
        assert "business_events" not in public.compact(
            public.Corpus.window(db, "u-1", 6)
        )
    finally:
        db.con.close()
    other = dataset.Corpus("finance")
    try:
        assert "business_events" not in public.compact(other.window("u-1", 6))
    finally:
        other.con.close()


def test_window_rejects_changed_journal_or_department_snapshot(operations_release):
    run = operations_release / "internet"
    journal = run / publisher.business_events.NAME
    original = journal.read_bytes()
    journal.write_bytes(original.replace(b"09:30", b"09:31", 1))
    with pytest.raises(ValueError, match="changed independent business events"):
        dataset.Corpus("internet")
    journal.write_bytes(original)
    source = json.loads((run / "manifest.json").read_text())
    source["business_departments"]["u-2"]["5"] = "Operations"
    public.write(run / "manifest.json", source)
    with pytest.raises(ValueError, match="changed business department assignments"):
        dataset.Corpus("internet")


def test_malformed_business_day_map_fails_before_export(runs):
    run = runs["internet"]
    source = _add_journal(run)
    assignments = source.pop("business_departments")
    # A list of 50 valid ordinals would pass a set-only check and crash window().
    for bad in (
        None,
        {},
        {**assignments, "u-1": list(assignments["u-1"])},
        {**assignments, "u-1": {**assignments["u-1"], "5": ["Operations"]}},
    ):
        public.write(run / "manifest.json", dict(source, business_departments=bad))
        with pytest.raises(ValueError, match="business department coverage"):
            publisher.publish(runs)
