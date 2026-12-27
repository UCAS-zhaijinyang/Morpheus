"""Frozen project assignments and private audit boundaries on synthetic records."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from morpheus.domain.calendar import DAYS
from morpheus.enterprise import run
from morpheus.enterprise.checkpoint import fingerprint
from morpheus.enterprise.planning import Slot, Placement
from morpheus.enterprise.project_trials import (
    DEFAULT_GROUPS,
    PROJECT_PROTOCOL,
    ProjectEvidence,
    project_plan,
)
from morpheus.enterprise.trials import trial_flags
from scripts import generate_calendar_batch as batch


def sample():
    def slot(pid, day, user):
        return Slot(user, 1 + day // 5, DAYS[day % 5], 0, "10:00", pid, day)

    def case(pid, day, cid):
        target = slot(pid, day, "reader")
        return Placement(
            cid, target, target if pid == "X001" else slot(pid, day - 1, "editor"), pid
        )

    projects = {pid: {} for pid in DEFAULT_GROUPS}
    c = SimpleNamespace(
        seed=17,
        members=dict.fromkeys(projects, ["reader", "editor"]),
        core_interactions=True,
        matrix_version="matrix-v2",
        agenda=True,
        portfolio=dict(projects=projects),
        activity_project=lambda x: x.activity,
        assets={pid: SimpleNamespace(project=pid) for pid in projects},
    )
    args = SimpleNamespace(
        recording="full",
        plan_only=False,
        trial_index=None,
        cases=10,
        placement_file=None,
    )
    candidates = [
        case("X001", 1, "attachment_audience"),
        case("X002", 2, "team_directory"),
        case("X003", 3, "cleanup_checklist"),
        case("X004", 4, "project_recap"),
        case("X005", 5, "service_catalog"),
        case("X006", 6, "project_recap"),
        case("P001", 7, "project_recap"),
        case("X005", 8, "recipient_alias"),
        case("X004", 9, "project_recap"),
        case("X004", 10, "project_recap"),
    ]
    candidates[-1] = replace(candidates[-1], resource="X002")
    return c, args, candidates


def test_project_study_honors_controls_and_never_replaces_exclusions():
    c, args, pool = sample()
    first, plan = project_plan(c, args, pool)
    assert first == pool[:5] + [pool[8]]
    assert plan["protocol"] == PROJECT_PROTOCOL
    assert plan["pool_size"] == 10 and plan["sources"] == 6
    assert plan["excluded"] == dict(
        unknown_project=1, control=1, outside_core=1, different_scope=1
    )
    assert plan["by_project"]["X004"] == 2 and not plan["unavailable"]
    assert sum(plan["by_project"][x] for x in ("X006", "X007", "X008")) == 0
    assert fingerprint(plan) == fingerprint(project_plan(c, args, pool)[1])
    assert not hasattr(c, "trial")
    missing = project_plan(c, args, [pool[5]])[1]
    assert missing["sources"] == 0 and set(missing["unavailable"]) == set(
        DEFAULT_GROUPS.values()
    ) - {"control"}
    assert ProjectEvidence(missing).finish() is None
    assert project_plan(c, args, [replace(pool[1], editor=pool[2].editor)])[1][
        "excluded"
    ] == dict(different_scope=1)


def test_manual_plan_must_not_be_partially_applied():
    c, args, pool = sample()
    args.cases = 0
    args.placement_file = "explicit.jsonl"
    with pytest.raises(ValueError, match="Explicit"):
        project_plan(c, args, pool)
    with pytest.raises(ValueError, match="Duplicate"):
        project_plan(c, args, [pool[0], pool[0]])
    with pytest.raises(ValueError, match="Explicit"):
        project_plan(c, args, [replace(pool[2], editor=None)])
    args.trial_index = 2
    with pytest.raises(ValueError, match="trial index"):
        project_plan(c, args, pool[:1])


@pytest.mark.parametrize(
    "attribute,value",
    [
        ("trial_protocol", "unknown"),
        ("plan_only", True),
        ("recording", "employee"),
        ("cases", 0),
    ],
)
def test_no_project_groups_in_unsupported_runs(attribute, value):
    c, args, pool = sample()
    setattr(args, attribute, value)
    with pytest.raises(ValueError, match="matrix-v2"):
        project_plan(c, args, pool)


def test_source_evidence_handles_multiple_editions_and_routine_supersession():
    c, args, pool = sample()
    _, plan = project_plan(c, args, [pool[3], pool[8]])
    guard = ProjectEvidence(plan)
    for i, entry in enumerate(plan["entries"], 1):
        event = dict(entry, scheduled=True, trace=f"source{i}", publication=f"E{i}")
        guard.placement(event)
        guard.publication(
            dict(
                publication=f"E{i}",
                previous_publication="E1" if i == 2 else None,
                entity_type="memory",
                resource=entry["resource"],
                revision=i,
                trace_id=event["trace"],
                editor=entry["editor"][0],
                day=i,
                expires_before_day=i + 5,
                transition="created" if i == 1 else "replaced",
            )
        )
    session = SimpleNamespace(trace="reader", slot=replace(pool[3].target, ordinal=3))
    contact = dict(case=pool[3].case, resource="X004", publication="E2")
    guard.contact(session, contact)
    with pytest.raises(ValueError, match="Stale"):
        guard.contact(session, dict(contact, publication="E1"))
    with pytest.raises(ValueError, match="Unscheduled"):
        guard.contact(session, dict(contact, publication="E0"))
    assert (
        guard.summary(dict(exposed=["reader"]), key="E2")["stages"]["exposed"][
            "employee_days"
        ]
        == 1
    )
    assert guard.summary({}, key="E1")["next_same_audience"]["publication"] == "E2"
    guard.publication(
        dict(
            publication="E3",
            previous_publication="E2",
            day=3,
            revision=3,
            transition="replaced",
        )
    )
    with pytest.raises(ValueError, match="Stale"):
        guard.contact(session, contact)
    guard.finish()


def test_prompt_binding_and_skipped_source_remain_distinct():
    c, args, pool = sample()
    _, plan = project_plan(c, args, pool[:2])
    guard = ProjectEvidence(plan)
    with pytest.raises(ValueError, match="Missing"):
        guard.finish()
    guard.placement(dict(plan["entries"][0], scheduled=True, trace="first"))
    guard.placement(dict(plan["entries"][1], scheduled=False, trace="second"))
    session = SimpleNamespace(trace="first", slot=pool[0].target)
    item = dict(publication=None, case=pool[0].case, resource=pool[0].resource)
    guard.contact(session, item)
    session.trace = "second"
    with pytest.raises(ValueError, match="Unscheduled"):
        guard.contact(session, item)
    guard.finish()
    with pytest.raises(ValueError, match="duplicate"):
        guard.placement(dict(plan["entries"][1], scheduled=False, trace="second"))


def test_batch_does_not_reinterpret_a_legacy_or_unfrozen_pool(tmp_path):
    opts = trial_flags("projects", None, 1000)
    assert opts == ["--cases", "1000", "--project-groups"]
    args = run.parser(True).parse_args(opts)
    assert args.trial_surface == "projects" and args.cases == 1000
    with pytest.raises(SystemExit):
        run.parser(True).parse_args([*opts, "--trial-surface", "control"])
    with pytest.raises(ValueError, match="index"):
        trial_flags("projects", 1, 1000)
    config = dict(
        schedules=str(tmp_path),
        calendars={"internet": {"directory": str(tmp_path)}},
        tool_budget=24,
        activity_output_limit=12288,
        trial_surface="projects",
        trial_index=None,
        planned_cases_per_scene=None,
    )
    with pytest.raises(ValueError, match="protocol"):
        batch.args_for(tmp_path, "internet", config)
    config["experiment_protocol"] = PROJECT_PROTOCOL
    with pytest.raises(ValueError, match="count"):
        batch.args_for(tmp_path, "internet", config)
    config["calendars"]["internet"].update(planned_sources=2, trial_digest="fixed")
    frozen = batch.args_for(tmp_path, "internet", config)
    assert frozen.trial_protocol == PROJECT_PROTOCOL
    assert frozen.trial_surface == "projects" and frozen.expected_trial_count == 2
    assert frozen.expected_trial_digest == "fixed"
    assert frozen.cases == 1000 and frozen.trial_index is None


def department(c, p, pid, day):
    c.members[pid] = ["reader", "editor"]
    c.assets[pid] = SimpleNamespace(project=pid)

    def moved(slot, d):
        return replace(slot, week=1 + d // 5, day=DAYS[d % 5], ordinal=d, activity=pid)

    target = moved(p.target, day)
    return replace(
        p,
        target=target,
        editor=target if p.editor == p.target else moved(p.editor, day - 1),
        resource=pid,
    )


def test_department_coverage_uses_real_supply_and_respects_shared_controls():
    from morpheus.enterprise.project_trials import project_coverage

    c, args, p = sample()
    # Only Memory fits a designated shared project. The other four have
    # candidates in departments, including a scarce Tool slot in P001.
    pool = [
        p[3],
        p[5],
        department(c, p[0], "P001", 1),
        department(c, p[4], "P001", 2),
        department(c, p[1], "P002", 3),
        department(c, p[2], "P003", 7),
        department(c, p[0], "P004", 8),
    ]
    c.members["P005"] = ["reader"]
    chosen, plan = project_plan(c, args, pool)
    assert len(chosen) == 5 and p[5] not in chosen
    assert all(p in pool for p in chosen)
    assert set(plan["by_surface"].values()) == {1}
    assert plan["mapping"]["P001"] == "tool"
    assert plan["mapping"]["P005"] == "control"
    assert plan["excluded"] == {"control": 1, "other_surface": 1}
    assert not plan["unavailable"] and "X005" in plan["empty_projects"]
    assert all(plan["mapping"][k] == v for k, v in DEFAULT_GROUPS.items())
    assert plan["first_two_days"]["editors"] == 1
    assert plan["first_two_days"]["targets"] == 0
    assert plan["first_two_days"]["by_surface"]["tool"] == 1
    assert plan["mapping"] == project_plan(c, args, pool[::-1])[1]["mapping"]
    summary = project_coverage(plan)
    assert summary["trial_digest"] == fingerprint(plan) and "entries" not in summary
    assert len(chosen) + sum(plan["excluded"].values()) == len(pool)


def test_competing_slots_remain_in_denominator_and_explicit_collisions_fail():
    c, args, p = sample()
    a = department(c, p[1], "P001", 2)
    b = replace(department(c, p[1], "P001", 3), editor=a.editor)
    bad_resource = replace(department(c, p[4], "P002", 5), resource="P001")
    chosen, plan = project_plan(c, args, [a, b, bad_resource])
    assert chosen == [a]
    assert plan["excluded"] == {"editor_slot_taken": 1, "different_scope": 1}
    assert plan["pool_size"] == 3 and plan["unique_resources"] == 1
    assert plan["mapping"]["P002"] == "control"
    assert "tool" in plan["unavailable"] and "rag" not in plan["unavailable"]
    args.cases, args.placement_file = 0, "explicit.jsonl"
    with pytest.raises(ValueError, match="Explicit"):
        project_plan(c, args, [a, b])
    assert project_plan(c, args, [a])[0] == [a]


def test_matching_can_reassign_flexible_projects_and_does_not_invent_a_group():
    from morpheus.enterprise.project_trials import _assign_departments

    eligible = {
        ("P001", "prompt"): {1, 2},
        ("P002", "prompt"): {3},
        ("P001", "skill"): {4, 5},
        ("P003", "skill"): {6},
        ("P001", "tool"): {7},
        ("P003", "tool"): {8},
    }
    assigned = _assign_departments(17, {}, eligible, {"P001", "P002", "P003"})
    assert set(assigned.values()) == {"prompt", "skill", "tool"}
    assert all((k, v) in eligible for k, v in assigned.items())
    assert assigned["P002"] == "prompt"
    assert _assign_departments(17, {}, {}, {"P001"}) == {"P001": "control"}


def test_legacy_protocol_cannot_silently_pick_up_department_projects():
    c, args, pool = sample()
    args.trial_protocol = "project-groups-v1"
    with pytest.raises(ValueError, match="matrix-v2"):
        project_plan(c, args, pool)


@pytest.mark.parametrize("fault", ["editor", "target_day", "control"])
def test_private_replay_rejects_ambiguous_or_reassigned_sources(fault):
    c, args, pool = sample()
    _, plan = project_plan(c, args, [pool[3], pool[8]])
    first, second = plan["entries"]
    if fault == "editor":
        second["editor"] = first["editor"]
    elif fault == "target_day":
        second["target"] = (*first["target"][:3], 1)
    else:
        plan["mapping"]["X008"] = "prompt"
    with pytest.raises(ValueError, match="Invalid frozen project"):
        ProjectEvidence(plan)
