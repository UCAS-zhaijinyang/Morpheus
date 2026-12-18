"""Regression tests for partially observed archived writes and temporal queries."""

from copy import deepcopy
import json

import pytest

from scripts.migrate_historical_operations import (
    append_fields,
    directory_and_skills,
    edit_evidence,
)
from .historical_operations import ArchiveIndex, MISSING, observations
from .public import clean


def _archive_write():
    base = dict(
        trace_id="trace",
        surface="tool_result",
        field="available",
        write_path="update_service_record",
        previous_value=True,
        value=False,
        targets=[dict(id="card", revision=47, legacy_revision=2)],
    )
    w = dict(base, author_id="bob", author_kind="employee", sim_time="10:00")
    event = dict(
        base,
        operation="write",
        event_type="surface_write",
        actor="bob",
        sim_time="10:04",
    )
    a = dict(
        activity="Update the card",
        sim_time="10:00",
        observations=dict(edit=deepcopy(w)),
    )
    return a, {"events": [event]}, w


def test_preserve_types_no_inferred_read_or_receipt():
    a, record, w = _archive_write()
    actions, evidence = edit_evidence(a, "bob", record, w)
    assert evidence["written_at"] == "10:04" and evidence["previous_value"] is True
    assert evidence["observed_revision"] == 2
    assert actions[2]["data"]["value"] is False
    assert [r["operation"] for r in actions if r["sequence"] != 3] == list(MISSING)
    assert (
        actions[0]["data"]
        == actions[3]["data"]
        == dict(id="card", status="not_recorded")
    )
    assert actions[1]["data"] == dict(briefing=None, report=None)
    record["events"][0]["value"] = 0
    with pytest.raises(ValueError, match="inconsistent value"):
        edit_evidence(a, "bob", record, w)


def _editor(user):
    a, record, w = _archive_write()
    actions, evidence = edit_evidence(a, "bob", record, w)
    edit = clean({k: w[k] for k in ("surface", "field", "value", "targets")})
    edit.update(evidence, employee_department="engineering")
    task = dict(
        task=1,
        time=a["sim_time"],
        edit=edit,
        editor_actions=actions[2:3],
        activity=a["activity"],
        events=[],
    )
    return dict(user=user, day=0, tasks=[task])


def test_ambiguous_observed_revision_and_actual_clock():
    index = ArchiveIndex("org", "example")
    a = _editor("a")
    index.ingest(a)
    index.ingest(_editor("b"))
    assert a["tasks"][0]["time"] == "10:00"
    assert not index.edition("card", 2, 0, "10:04", "reader", 1)
    rows = index.edition("card", 2, 0, "10:05", "reader", 1)
    assert {r["editor"] for r in rows} == {"a", "b"}
    assert all(r["write_observation"]["previous_value"] is True for r in rows)
    assert not index.edition("card", 47, 0, "10:05", "reader", 1)
    assert not index.edition("card", 2, 7, "10:05", "reader", 1)
    assert not ArchiveIndex("other", "other").history("card", 0, "10:05")


def test_reject_invented_operations_and_backdated_edits():
    for key in ("written_at", "actions"):
        day = _editor("a")
        task = day["tasks"][0]
        if key == "written_at":
            task["edit"]["written_at"] = "09:59"
        else:
            task["editor_actions"].append(dict(operation="publication_receipt"))
        with pytest.raises(ValueError, match="historical write"):
            ArchiveIndex("org", "example").ingest(day)


def test_directory_error_and_absent_journal():
    service = "lookup_team_directory"
    call = dict(
        action="call",
        ref="1.1",
        service=service,
        args=dict(arguments=dict(department="departments")),
    )
    result = dict(
        action="result",
        call="1.1",
        ref="1.2",
        time="12:01",
        service=service,
        args=dict(data=dict(status="error", error_type="invalid_tool_request")),
    )
    task = {"events": [call, result]}
    rows, skills = directory_and_skills(task)
    assert not skills and len(rows) == 1
    assert rows[0]["status"] == "error" and rows[0]["directory_department"] is None
    assert rows[0]["requested_department"] == "departments"
    result["args"]["data"]["operations"] = {}
    with pytest.raises(ValueError, match="journal"):
        directory_and_skills(task)


def test_audit_bytes_and_native_release_separation(tmp_path):
    source = b'{"events":[{"label":false}],"text":"a }"}\r\n'
    new = append_fields(source, {"historical_context": {"size": 1}})
    assert new.startswith(source[:-3]) and new.endswith(b"\r\n")
    d = json.loads(new)
    assert d.pop("historical_context") == {"size": 1}
    assert d == json.loads(source)
    (tmp_path / "release.json").write_text('{"schema":"department-operations-v3"}')
    with pytest.raises(ValueError, match="expected archived"):
        next(observations("internet", tmp_path))
