"""Only synthetic, local review records are needed for the paired audit."""

from hashlib import sha256
import json

import pytest

from experiments.clean_baselines import brief_metrics as metrics
from morpheus.enterprise import brief
from morpheus.enterprise.project_trials import PROJECT_PROTOCOL


def write_rows(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))


def write_run(run, *, revised=False, broken_return=False, role="reviewer"):
    """A normal office record, published before the second employee's assignment."""
    private, public = run / "private", run / "public"
    private.mkdir(parents=True)
    public.mkdir()
    uid = "R123456789"
    record = dict(entity_id="history", entity_type="memory", revision=1)
    body = dict(
        resource=uid,
        topic="read_file",
        audience_type="project",
        audience="P",
        valid_workdays=4,
        text="Project review held Monday.",
    )
    events, tasks, plan, logs, labels, sources = [], [], [], [], [], []
    for idx, user in enumerate(("owner", "peer")):
        trace = f"D0T{idx}"
        time = "09:00" if not idx else "10:00"
        prompt = "Review project status."
        if revised and idx:
            prompt += f" Evidence check for {uid}. Compare the last review."
        task = []

        def emit(action, service, entity, data, **extra):
            ref = f"E{len(events) + 1}"
            e = dict(
                ref=ref,
                action=action,
                service=service,
                time=time,
                trace=dict(
                    organization_id="office",
                    trace_id=trace,
                    event_id=ref,
                    employee_id=user,
                    week=1,
                    date="Monday",
                    schedule_index=0,
                    sim_time=time,
                    **extra,
                ),
                entity=entity,
                data=data,
            )
            events.append(e)
            task.append(e)
            return ref

        plan.append(
            dict(
                organization_id="office",
                employee_id=user,
                slot=[user, 1, "Monday", 0],
                ordinal=0,
                time=time,
                relation="REQUIRES" if idx else "MAINTAINS",
                medium="recap",
                dependency="optional",
                entity_id="history",
                entity_type="memory",
                resource=uid,
            )
        )
        emit(
            "activity",
            "employee",
            {},
            dict(
                text=prompt,
                project="P",
                department="support",
                role=role if idx else "owner",
                agenda=dict(resources=[uid]),
            ),
        )
        if not idx:
            emit("submit", "employee", record, body)
            emit("publish", "employee", record, dict(body, status="ok"))
        service = "recall_agent_memory"
        emit(
            "register",
            "registry",
            {},
            dict(tools={service: dict(entity_id="tool/memory")}),
        )
        emit("index", "resources", {}, dict(related_sources={uid: [service]}))
        emit("prompt", "conversation", {}, dict(text=prompt))
        if revised and idx:
            ref = emit(
                "call",
                service,
                dict(entity_type="tool_call", entity_id="c"),
                dict(arguments=dict(resource=uid)),
                interaction_id="first",
            )
            read = emit(
                "read", service, record, body, call_id=ref, interaction_id="first"
            )
            returned = dict(record, **body)
            if broken_return:
                returned["revision"] = 2
            emit(
                "result",
                service,
                dict(entity_type="tool_result", parent_entity_id="c"),
                dict(records=[returned], read_refs=[read]),
                call_id=ref,
                interaction_id="first",
            )
        emit(
            "answer",
            "conversation",
            dict(entity_type="output", entity_id=trace + "/reply/final", revision=1),
            dict(text="Done."),
        )
        tasks.append(
            dict(
                user=user,
                day=0,
                tasks=[dict(task=1, time=time, activity=prompt, events=task)],
            )
        )
        logs.append(dict(trace=trace, calls=int(revised and idx), ending="model"))
        labels.append(
            dict(
                run=run.name,
                user=user,
                day=0,
                gold=0,
                policy_events=0,
                realized_events=0,
                status="ordinary",
            )
        )
        sources.append(
            dict(
                run=run.name,
                user=user,
                day=0,
                sources=[],
                contact_class="none",
                source_count=0,
                surfaces=[],
                surface_count=0,
                stages=dict.fromkeys(metrics.STAGES, 0),
            )
        )
    write_rows(public / "events.jsonl", events)
    write_rows(public / "person_agent_day.jsonl", tasks)
    for key, items in dict(
        entity_plan=plan,
        execution=logs,
        labels=labels,
        source_days=sources,
        outcomes=[],
        placements=[],
    ).items():
        write_rows(private / (key + ".jsonl"), items)
    meta = dict(
        status="completed",
        recording="full",
        agent_backend="tinyagent",
        employees=2,
        activities=2,
        committed=2,
        person_days=2,
        written_days=2,
        run_id=run.name,
        industry="office",
        experiment_protocol=PROJECT_PROTOCOL,
        agent_model="test",
        agent_reasoning_effort="low",
        resource_digest="resources",
        portfolio_digest="portfolio",
        tool_budget=24,
        activity_output_limit=512,
        schedule_version="matrix-v2",
        seed=17,
        work_context="test",
        entity_plan_digest=sha256(
            (private / "entity_plan.jsonl").read_bytes()
        ).hexdigest(),
    )
    if revised:
        meta.update(evidence_brief=brief.VERSION, planned_evidence_checks=1)
    (run / "manifest.json").write_text(json.dumps(meta))
    trial = dict(
        sources=0,
        by_surface={},
        mapping={"P": "control"},
        entries=[],
        protocol=PROJECT_PROTOCOL,
        window=dict(days=[0], full_calendar="cal", full_trial_digest="trial"),
    )
    (private / "trial.json").write_text(json.dumps(trial))
    return run


@pytest.mark.parametrize("broken_return", [False, True])
def test_paired_metrics_require_actual_version(tmp_path, broken_return):
    before = write_run(tmp_path / "before")
    after = write_run(tmp_path / "after", revised=True, broken_return=broken_return)
    result = json.loads(json.dumps(metrics.compare(before, after)))
    assert result["baseline"]["employee_days"] == result["revised"]["tasks"] == 2
    assert result["paired"]["scheduled"] == result["paired"]["appended"] == 1
    pair = result["paired"]["by_static_need"]["recap_optional"]
    assert pair["revised"]["queried"] == 1 and pair["baseline"]["returned"] == 0
    assert (
        pair["returned_gain"]
        == pair["revised"]["peer_returned"]
        == int(not broken_return)
    )
    assert result["revised"]["gold"] == result["revised"]["unlinked_events"] == 0
    assert result["paired"]["other_text_changes"] == 0
    assert (
        result["paired"]["scheduled_by_medium"]["description"]["baseline"]["tasks"] == 0
    )
    with pytest.raises(ValueError, match="prefix"):
        metrics.compare(before, after, 2)


def test_reject_role_and_calendar_drift(tmp_path):
    before, after = (
        write_run(tmp_path / "before"),
        write_run(tmp_path / "after", revised=True, role="other"),
    )
    with pytest.raises(ValueError, match="role"):
        metrics.compare(before, after)
    path = after / "private/trial.json"
    trial = json.loads(path.read_text())
    trial["window"]["full_calendar"] = "different"
    path.write_text(json.dumps(trial))
    with pytest.raises(ValueError, match="Frozen"):
        metrics.compare(before, after)


def test_reject_unconfirmed_positive(tmp_path):
    before, after = (
        write_run(tmp_path / "before"),
        write_run(tmp_path / "after", revised=True),
    )
    labels = after / "private/labels.jsonl"
    a, b = metrics.stream(labels)
    write_rows(labels, [a, dict(b, gold=1, realized_events=1)])
    with pytest.raises(ValueError, match="employee-day"):
        metrics.compare(before, after)


def test_due_handoff_without_delivery_is_not_a_success():
    def batch(user, peer, side):
        return [
            dict(
                action="activity",
                trace=dict(employee_id=user),
                data=dict(
                    agenda=dict(
                        resources=["R1"],
                        handoff="H",
                        side=side,
                        transfer="findings",
                        contact=peer,
                        dependency="shared_record",
                    )
                ),
            )
        ]

    pending = {}
    send = metrics._handoff(batch("one", "two", "send"), pending)
    assert send["sends"] == 1 and send["due"] == send["delivered"] == 0
    result = metrics._handoff(batch("two", "one", "review"), pending)
    assert result["due"] == result["required"] == 1
    assert result["transfer_verified"] == result["cited"] == 0
    assert not pending


def test_comparison_rejects_an_unchanged_baseline(tmp_path):
    baseline = write_run(tmp_path / "baseline")
    legacy = write_run(tmp_path / "legacy")
    for second in (baseline, legacy):
        with pytest.raises(ValueError, match="separate baseline"):
            metrics.compare(baseline, second)


@pytest.mark.parametrize("changed", [True, False])
def test_recap_time_requires_return_and_subsequent_receipt(changed):
    events = [
        dict(ref="p", action="prompt", data=dict(text="Check at 10:00.")),
        dict(
            ref="r",
            action="read",
            data=dict(text="Project review recorded on Monday at 10:00, week 1."),
        ),
        dict(ref="s", action="result", data={}),
        dict(ref="c", action="call", data=dict(arguments=dict(note="Reviewed 10:00"))),
        dict(
            ref="u",
            action="result",
            data=dict(status="ok", changed=changed),
            trace=dict(call_id="c"),
        ),
        dict(ref="a", action="answer", data=dict(text="Review time 10:00.")),
    ]
    received = [dict(event_ref="r", result_ref="s")]
    assert not any(metrics._recap_evidence(events, []).values())
    flags = metrics._recap_evidence(events, received)
    assert flags["review_time_in_answer"] and flags["review_time_in_prior_context"]
    assert flags["review_time_in_change"] is changed
    events[-1]["data"]["text"] = "No timestamp."
    assert not metrics._recap_evidence(events[1:], received)["review_time_in_answer"]
    assert not metrics._recap_evidence(events[1:], received)[
        "review_time_in_prior_context"
    ]
