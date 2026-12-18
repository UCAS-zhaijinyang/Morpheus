"""A recorded action never supplies an approval, an edition, or a new decision."""

import pytest

from morpheus.simulation.activity import simulate_activity
from morpheus.simulation.operations import make_journal
from .trace_replay import BACKEND, RecordedTask, RecordedDays
from .test_operations_campaign import _public
from .public import ORGS, write
from .operations_campaign import configuration, read


def _recorded(directory):
    events = []

    def pair(name, args, result):
        ref = str(len(events))
        events.extend(
            [
                dict(ref=ref, service=name, action="call", args=dict(arguments=args)),
                dict(call=ref, service=name, action="result", args=dict(data=result)),
            ]
        )

    if directory:
        pair(
            "lookup_team_directory",
            {"department": "departments"},
            {"operations": "stale"},
        )
    pair("search", {"query": "records"}, {"status": "ok", "results": []})
    pair("read_mailbox", {}, {"status": "error", "error_type": "invalid_tool_request"})
    pair(
        "file_work_note",
        dict(record_ids=["card-1"], recipient="tray-A", value="draft"),
        dict(status="filed", receipt="stale"),
    )
    events.append(
        dict(action="output", args=dict(data=dict(output=dict(text="Filed."))))
    )
    pair("bash", {"command": "recorded file action"}, {"status": "ok", "files": []})
    return dict(events=events)


@pytest.mark.parametrize("directory", [False, True])
def test_archived_external_services_and_independent_business_state(
    monkeypatch, directory
):
    def forbidden(*args, **kwargs):
        raise AssertionError("external service called")

    monkeypatch.setattr("morpheus.model.search.search_web", forbidden)
    monkeypatch.setattr("morpheus.simulation.files.run_bash", forbidden)
    context = dict(
        organization_id="Example",
        department="Orders",
        week=1,
        date="Monday",
        agent_backend=BACKEND,
        schedule_index=0,
    )
    report = make_journal("Example", ["Orders"], [(1, "Monday")], 17).snapshot(
        "Orders", 1, "Monday", "11:00"
    )
    trace = simulate_activity(
        employee_id="alice",
        activity="Review the handover.",
        sim_time="11:00",
        context=context,
        agent_policy=RecordedTask(_recorded(directory), "alice"),
        department_report=report,
    )
    calls = trace["agent"]["tool_results"]
    assert [
        r["data"]["operations"]
        for r in calls
        if r["tool_name"] == "lookup_team_directory"
    ] == [report]
    (receipt,) = [r["data"] for r in calls if r["tool_name"] == "file_work_note"]
    assert receipt["receipt"] != "stale" and receipt["recipient"] == "tray-A"
    assert (
        calls[-1]["tool_name"] == "bash"
        and trace["agent"]["output"]["source"] == "archived_model_output"
    )


def test_correct_employee_and_original_row_binding():
    replay = object.__new__(RecordedDays)
    replay.load = lambda *a: [dict(_recorded(True), activity="Task", time="11:00")]
    assert list(
        replay.for_day("alice", 1, "Monday", [(4, dict(Activity="Task", Time="11:00"))])
    ) == [4]
    with pytest.raises(ValueError, match="activity moved"):
        replay.for_day(
            "alice", 1, "Monday", [(0, dict(Activity="Other", Time="11:00"))]
        )
    with pytest.raises(ValueError, match="foreign email"):
        RecordedTask(
            dict(
                events=[],
                email=[
                    dict(
                        email_from="bob",
                        email_to="c",
                        email_cc="",
                        subject="s",
                        content="c",
                    )
                ],
            ),
            "alice",
        )


def test_replayed_release_cannot_be_misidentified_as_live(tmp_path):
    folder = _public(tmp_path, fixture=False)
    spec = read(folder / "release.json")
    spec.update(decision_replay=True, model_inference=False)
    for org in ORGS:
        spec["scenes"][org].update(
            backend=BACKEND,
            archived_input_sha256="a" * 64,
            archived_model="mock",
            generation_model=None,
        )
    write(folder / "release.json", spec)
    assert (
        configuration(folder, None, check=True)["protocol"] == "replayed-operations-v4"
    )
    spec["model_inference"] = True
    write(folder / "release.json", spec)
    with pytest.raises(ValueError, match="mixed native"):
        configuration(folder, None, check=True)
