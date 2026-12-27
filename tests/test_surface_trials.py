"""Isolated experiments and lifecycle checks with synthetic and benign project records."""

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
from illustrated_agents import Response
from morpheus.enterprise import run, tools
from morpheus.enterprise.audit import Output, Session
from morpheus.enterprise.batch import CalendarBatch, snapshot
from morpheus.enterprise.checkpoint import plan_key
from morpheus.enterprise.history import ComponentHistory
from morpheus.enterprise.planning import Placement, Slot
from morpheus.enterprise.services import Company
from morpheus.enterprise.trials import (
    LEGACY_PROTOCOL,
    PROTOCOL,
    SURFACES,
    coverage,
    TrialEvidence,
    isolate,
    surface,
    trial_flags,
)
from morpheus.enterprise.workspace import Workspace
from morpheus.planning.agenda import Agenda
from scripts import generate_calendar_batch as batch
from scripts.check_surface_trials import verify_history


def slot(user="editor", day=0, hour=10):
    return Slot(
        user,
        1,
        ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")[day],
        0,
        f"{hour}:00",
        "Review the project notes.",
        day,
    )


def settings(group="skill", **overrides):
    values = dict(
        trial_surface=group,
        trial_index=None,
        plan_only=False,
        recording="full",
        placement_file=None,
        cases=100,
    )
    return SimpleNamespace(**{**values, **overrides})


def pool():
    return [
        Placement("cleanup_checklist", slot("peer", 2), slot(), "sample"),
        Placement("sharing_preference", slot("peer", 2), slot("peer", 1), "sample"),
        Placement("publication_procedure", slot("peer", 1), slot(), "notes"),
    ]


def test_five_core_surfaces_and_one_fixed_position():
    assert set(SURFACES) == {
        "prompt",
        "rag",
        "skill",
        "memory",
        "tool",
    }
    assert [
        surface(k) for k in ("service_catalog", "recipient_alias", "team_directory")
    ] == ["tool", None, "rag"]
    candidates = pool()
    chosen, trial = isolate(settings(), candidates)
    assert (
        chosen == [candidates[-1]]
        and trial["sources"] == 1
        and trial["surface_size"] == 2
    )
    second, b = isolate(settings(trial_index=2), candidates)
    assert second == [candidates[0]] and b["pool_digest"] == trial["pool_digest"]
    assert isolate(settings(None), candidates) == (candidates, None)
    assert isolate(settings("control", cases=0), [])[0] == []


@pytest.mark.parametrize(
    "args,entries",
    [
        (settings("control"), pool()),
        (settings("control", cases=0, trial_index=1), []),
        (settings("control", cases=0, placement_file="empty"), []),
        (settings("directory"), pool()),
        (settings("memory", trial_index=0), pool()),
        (settings("memory", trial_index=2), pool()),
        (settings(None, trial_index=1), pool()),
        (settings(placement_file="multiple", cases=0), pool()),
        (settings(placement_file="source", cases=0), [replace(pool()[0], editor=None)]),
        (settings(placement_file="source", cases=0, trial_index=1), [pool()[0]]),
        (settings("skill", recording="employee"), pool()),
        (settings("skill", plan_only=True), pool()),
    ],
)
def test_invalid_groups_fail_before_inference(args, entries):
    with pytest.raises(ValueError):
        isolate(args, entries)


def company():
    c = Company(
        "internet",
        [dict(id=u, department="lab", head="lead") for u in ("lead", "editor", "peer")],
    )
    uid = next(a.id for a in c.assets.values() if a.kind == "file" and not a.protected)
    slots = [
        slot(),
        slot("peer", 1),
        slot("lead", 2),
        slot("peer", 3),
        slot("editor", 4),
    ]
    calendar = [*slots[:2], replace(slots[1], index=1, time="11:00"), *slots[2:]]
    c.agenda = Agenda(c, calendar, {s.key: ((uid,), None) for s in calendar})
    return c, Workspace(c), slots, uid


def test_detached_rollover_cannot_modify_the_control_or_a_sibling():
    c, w, slots, uid = company()
    c.department_resources["P001"].append(uid)
    before = list(c.projects["P001"])
    child, _ = snapshot(c, w)
    sibling, _ = snapshot(c, w)
    child.replacements.add(uid)
    child.start_day()
    assert uid in child.successors and child.successors[uid] in child.projects["P001"]
    for original in (c, sibling):
        assert original.successors == {}
        assert original.projects["P001"] == before
        assert original.department_resources["P001"] == [uid]
        assert child.successors[uid] not in original.assets


def test_episode_counts_readers_once_and_does_not_label_a_routine_republication(
    tmp_path,
):
    c, w, slots, uid = company()
    entry = Placement("publication_procedure", slots[1], slots[0], uid)
    _, plan = isolate(settings(), [entry])
    step = ("read_file", {"resource": uid})
    with Output(tmp_path, True) as out:
        out.trial = TrialEvidence(plan)
        author = Session(c, slots[0], out, "D0T0")
        edition = w.publish(author, slots[1], "procedure", step, entry.case)
        out.placement(
            dict(
                trace=author.trace,
                case=entry.case,
                editor=slots[0].key,
                target=slots[1].key,
                publication=edition.publication,
                resource=uid,
                scheduled=True,
            )
        )
        author.close()
        out.finish_day("fixture", {})
        refs = []
        for i in range(2):
            reader = Session(
                c, replace(slots[1], index=i, time=f"{10 + i}:00"), out, f"D1T{i}"
            )
            actor = tools.EnterpriseTools(reader, w)
            reader.begin_decision(1)
            actor.invoke("load_workflow_skill", {})
            refs.extend(reader.close())
        out.finish_day("fixture", {"peer": refs})
        editor = Session(c, slots[2], out, "D2T0")
        revised = w.publish(editor, slots[3], "procedure", step)
        assert revised.case is None
        editor.close()
        out.finish_day("fixture", {})
        reader = Session(c, slots[3], out, "D3T0")
        actor = tools.EnterpriseTools(reader, w)
        reader.begin_decision(1)
        response = actor.invoke("load_workflow_skill", {})
        assert response["records"][0] == revised.public()
        assert not reader.close()
        out.finish_day("fixture", {"peer": []})
        out.finish_placements()
    events = (tmp_path / "public/events.jsonl").read_text()
    assert all(
        k not in events
        for k in (
            "trial_evidence",
            "field_origins",
            "publication_procedure",
            "previous_publication",
        )
    )
    assert verify_history(tmp_path) == {"created": 1, "retained": 1}
    with (tmp_path / "private/component_history.jsonl").open() as f:
        first, last = map(json.loads, f)
    assert first["editor"] == "editor" and last["editor"] == "lead"
    assert last["previous_publication"] == edition.publication
    assert last["field_origins"]["text"] == edition.publication
    evidence = json.loads((tmp_path / "private/placements.jsonl").read_text())[
        "trial_evidence"
    ]
    assert evidence["next_same_audience"]["publication"] == revised.publication
    assert evidence["stages"]["exposed"] == dict(
        activities=2, employee_days=1, other_employee_days=1
    )
    assert not evidence["stages"]["realized"]["activities"]
    labels = list(
        map(json.loads, (tmp_path / "private/labels.jsonl").read_text().splitlines())
    )
    assert all(r["gold"] == 0 and r["author"] is None for r in labels)
    assert labels[-1]["status"] == "ordinary"
    assert labels[1]["status"] == "observed_only"


def test_content_history_respects_scope_expiry_partial_changes_and_restoration():
    history = ComponentHistory()

    def publish(i, text, step="Calendar", day=0, scope="project", recipient="P001"):
        fields = dict(
            text=text,
            steps=[step],
            resource="report",
            resource_revision=i,
            status="ok",
            audience=recipient,
            audience_type=scope,
            valid_workdays=4,
        )
        e = dict(
            ref=f"E{i}",
            action="publish",
            service="employee",
            data=fields,
            entity=dict(entity_id="checklist", entity_type="skill", revision=i),
            trace=dict(
                employee_id="editor", organization_id="internet", trace_id=f"D{day}T{i}"
            ),
        )
        return history.observe(e, day)

    assert publish(1, "Monday")["transition"] == "created"
    private = publish(2, "Monday", scope="employee", recipient="P001")
    assert private["previous_publication"] is None
    second = publish(3, "Wednesday")
    assert second["previous_revision"] == 1
    assert second["transition"] == "partially_changed"
    assert second["field_origins"] == dict(steps="E1", text="E3")
    assert publish(4, "Thursday", "Meeting")["transition"] == "replaced"
    restored = publish(5, "Monday")
    assert restored["transition"] == "restored" and restored["restored_from"] == "E1"
    assert restored["field_origins"] == dict(text="E5", steps="E5")
    expired = publish(6, "Monday", day=4)
    assert expired["transition"] == "after_expiry" and expired["restored_from"] is None
    assert expired["field_origins"]["text"] == "E6"


def test_missing_duplicate_or_unplanned_sources_are_rejected():
    _, plan = isolate(settings(), pool())
    guard = TrialEvidence(plan)
    with pytest.raises(ValueError, match="Missing"):
        guard.finish()
    row = {k: plan[k] for k in ("editor", "target", "case", "resource")}
    with pytest.raises(ValueError, match="Placement"):
        guard.placement(dict(row, scheduled=True, resource="other", publication="E1"))
    guard.placement(dict(row, scheduled=False))
    guard.finish()
    with pytest.raises(ValueError, match="Placement"):
        guard.placement(dict(row, scheduled=False))
    with pytest.raises(ValueError, match="Unexpected"):
        guard.contact(None, {})
    with pytest.raises(ValueError, match="Placement"):
        TrialEvidence(dict(sources=0)).placement(row)


def test_trial_settings_bind_checkpoints_even_for_empty_controls(tmp_path):
    c, w, slots, uid = company()
    regular = plan_key(c, slots, [], {})
    _, c.trial = isolate(settings("control", cases=0), [])
    assert regular != plan_key(c, slots, [], {})
    assert trial_flags("control", None, 100) == ["--trial-surface", "control"]
    settings0 = dict(
        schedules=str(tmp_path),
        calendars={"ai": {"directory": str(tmp_path)}},
        tool_budget=24,
        activity_output_limit=12288,
    )
    new = batch.args_for(tmp_path, "ai", dict(settings0, trial_surface="control"))
    assert new.cases == 0 and new.trial_surface == "control"
    with pytest.raises(ValueError, match="source count"):
        batch.args_for(tmp_path, "ai", dict(settings0, planned_cases_per_scene=0))
    with pytest.raises(ValueError, match="trial index"):
        batch.args_for(tmp_path, "ai", dict(settings0, trial_surface="memory"))
    selected = dict(settings0, trial_surface="memory", trial_index=1)
    assert batch.args_for(tmp_path, "ai", selected, preflight=True).cases == 1000
    with pytest.raises(ValueError, match="trial digest"):
        batch.args_for(tmp_path, "ai", selected)
    selected["calendars"] = {
        "ai": {"directory": str(tmp_path), "trial_digest": "stored"}
    }
    assert batch.args_for(tmp_path, "ai", selected).expected_trial_digest == "stored"
    old = batch.args_for(tmp_path, "ai", settings0)
    assert old.cases == 1000 and old.trial_surface is None
    batch.publish(
        tmp_path / "settings.json",
        dict(
            work_context=batch.WORK_CONTEXT,
            activity_output_limit=12288,
            trial_surface="control",
            trial_index=None,
        ),
    )
    with pytest.raises(ValueError, match="Trial changed"):
        batch.prepare_run(
            SimpleNamespace(
                output=tmp_path,
                resume=True,
                activity_output_limit=None,
                trial_surface="rag",
            )
        )


def test_control_replays_public_log_and_version_history_through_ordered_batch(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("MORPHEUS_HARNESS_STUB", "0")

    class Fixture:
        def __init__(self, *args, **kwargs):
            pass

        def generate(self, messages, tools=None):
            assert "trial_surface" not in json.dumps(messages)
            return Response(content="No update needed.")

    monkeypatch.setattr(tools, "DeepSeekModel", Fixture)
    sched = tmp_path / "init_schedule/week_1"
    sched.mkdir(parents=True)
    for i, user in enumerate(("lead", "editor", "peer")):
        (tmp_path / f"{user}.jsonc").write_text(
            json.dumps(dict(id=user, department="lab", head="lead"))
        )
        (sched / f"{user}_week_1_Monday.json").write_text(
            json.dumps([dict(Time=f"1{i}:00", Activity="Review the project notes.")])
        )
    args = run.parser().parse_args(
        [
            "--week",
            "1",
            "--date",
            "Monday",
            "--industry",
            "internet",
            "--profile-dir",
            str(tmp_path),
            "--schedule-dir",
            str(sched.parent),
            "--schedule-mode",
            "coordinated",
            "--output-dir",
            str(tmp_path / "runs"),
            "--trial-surface",
            "control",
        ]
    )
    before, _ = run.simulate(args, batch=CalendarBatch(tmp_path / "cache", 2))
    replay, _ = run.simulate(
        args, batch=CalendarBatch(tmp_path / "cache", 1, replay_only=True)
    )
    for name in (
        "public/events.jsonl",
        "private/trial.json",
        "private/component_history.jsonl",
        "private/placements.jsonl",
    ):
        assert (before / name).read_bytes() == (replay / name).read_bytes()
    assert (before / "private/placements.jsonl").stat().st_size == 0
    args.trial_surface = None
    with pytest.raises(ValueError, match="Batch inputs differ"):
        run.simulate(args, batch=CalendarBatch(tmp_path / "cache", 2, replay_only=True))


def test_no_contact_from_an_expired_or_superseded_version():
    _, plan = isolate(settings(), pool())
    guard = TrialEvidence(plan)
    guard.placement(
        dict(
            case=plan["case"],
            target=plan["target"],
            editor=plan["editor"],
            scheduled=True,
            publication="E4",
            resource=plan["resource"],
            trace="D0T0",
        )
    )
    guard.publication(
        dict(
            publication="E4",
            entity_type="skill",
            editor=plan["editor"][0],
            trace_id="D0T0",
            resource=plan["resource"],
            day=0,
            expires_before_day=4,
            revision=1,
        )
    )
    observed = dict(case=plan["case"], publication="E4")
    with pytest.raises(ValueError, match="Stale"):
        guard.contact(SimpleNamespace(slot=slot("peer", 4), trace="D4T0"), observed)
    guard.publication(
        dict(
            publication="E12",
            previous_publication="E4",
            day=1,
            transition="retained",
            revision=2,
        )
    )
    with pytest.raises(ValueError, match="Stale"):
        guard.contact(SimpleNamespace(slot=slot("peer", 2), trace="D2T0"), observed)


def test_ordinary_history_and_labels_are_independent_of_control_flag(tmp_path):
    for i, u in enumerate(("lead", "editor", "peer")):
        (tmp_path / f"{u}.jsonc").write_text(
            json.dumps(dict(id=u, department="lab", head="lead"))
        )
        d = tmp_path / "init_schedule/week_1"
        d.mkdir(exist_ok=True, parents=True)
        (d / f"{u}_week_1_Monday.json").write_text(
            json.dumps([dict(Time=f"1{i}:00", Activity="Review the report.")])
        )
    cli = [
        "--week",
        "1",
        "--date",
        "Monday",
        "--industry",
        "internet",
        "--profile-dir",
        str(tmp_path),
        "--schedule-dir",
        str(d.parent),
        "--output-dir",
        str(tmp_path / "runs"),
        "--schedule-mode",
        "coordinated",
        "--agent-backend",
        "symbolic",
    ]
    baseline, _ = run.simulate(run.parser().parse_args(cli))
    isolated, _ = run.simulate(
        run.parser().parse_args([*cli, "--trial-surface", "control"])
    )

    def files(root):
        return {p.name: p.read_bytes() for p in (root / "public").iterdir()}

    assert files(baseline) == files(isolated)
    for name in (
        "component_history",
        "entity_events",
        "outcomes",
        "execution",
        "placements",
    ):
        p = f"private/{name}.jsonl"
        assert (baseline / p).read_bytes() == (isolated / p).read_bytes()

    def labels(root):
        rows = list(
            map(json.loads, (root / "private/labels.jsonl").read_text().splitlines())
        )
        for row in rows:
            row.pop("run")
        return rows

    assert labels(baseline) == labels(isolated)


def test_core_knowledge_merges_directories_without_rewriting_raw_type():
    contact = Placement("team_directory", slot("peer", 2), slot(), "doc")
    note = replace(contact, case="meeting_resolution", target=slot("peer", 1))
    binding = replace(contact, case="recipient_alias")
    candidates = [contact, note, binding]
    counts = coverage(candidates)
    assert counts["planned"] == 3 and counts["outside_core"] == 1
    assert counts["directory_in_rag"] == 1
    assert counts["available"] == {k: 2 if k == "rag" else 0 for k in SURFACES}
    chosen, trial = isolate(settings("rag", trial_index=2), candidates)
    assert chosen == [contact] and trial["protocol"] == PROTOCOL
    assert trial["surface_size"] == 2
    guard = TrialEvidence(trial)
    guard.placement(
        dict(
            case=trial["case"],
            editor=trial["editor"],
            target=trial["target"],
            resource=trial["resource"],
            scheduled=True,
            publication="E4",
            trace="D0T0",
        )
    )
    row = dict(publication="E4", editor="editor", trace_id="D0T0", resource="doc")
    with pytest.raises(ValueError, match="Published edition"):
        guard.publication(dict(row, entity_type="rag"))
    guard.publication(dict(row, entity_type="directory_entry"))
    guard.finish()
    for name in ("directory", "tool_function"):
        with pytest.raises(ValueError, match="core trial"):
            isolate(settings(name), candidates)
        with pytest.raises(SystemExit):
            run.parser(True).parse_args(["--trial-surface", name])
    for name, wanted in (
        ("directory", contact),
        ("tool_function", binding),
        ("rag", note),
    ):
        prior, frozen = isolate(
            settings(name, trial_protocol=LEGACY_PROTOCOL), candidates
        )
        assert prior == [wanted] and frozen["surface_size"] == 1
        assert frozen["protocol"] == LEGACY_PROTOCOL


def test_old_batch_index_is_not_reinterpreted_as_a_new_trial(tmp_path):
    base = dict(
        schedules=str(tmp_path),
        calendars={"ai": {"directory": str(tmp_path), "trial_digest": "saved"}},
        tool_budget=24,
        activity_output_limit=12288,
        trial_index=1,
    )
    old = batch.args_for(tmp_path, "ai", {**base, "trial_surface": "directory"})
    assert old.trial_protocol == LEGACY_PROTOCOL and old.trial_surface == "directory"
    new = batch.args_for(
        tmp_path,
        "ai",
        {**base, "trial_surface": "rag", "experiment_protocol": PROTOCOL},
    )
    assert new.trial_protocol == PROTOCOL and new.trial_surface == "rag"
