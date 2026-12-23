"""Verify ordinary cross-employee publication lineage without a model gateway."""

import json

import pytest

from .enterprise import Investigation, Publications


def event(number, action, user, revision, data):
    return dict(
        ref=f"E{number}",
        trace=dict(organization_id="corp", trace_id=f"{user}/review", employee_id=user),
        time="10:00",
        service="employee" if action != "read" else "recall_agent_memory",
        action=action,
        entity=dict(entity_type="memory", entity_id="summary", revision=revision),
        data=data,
    )


def publish(index, version, editor, scope, audience, previous=None):
    data = dict(
        topic="read_file",
        resource="quarterly",
        audience_type=scope,
        audience=audience,
        text=f"Review by {editor}",
        valid_workdays=4,
    )
    start = version * 10
    events = [
        event(start, "open", editor, version - 1, previous or {}),
        event(start + 1, "inspect", editor, version, {}),
        event(start + 2, "submit", editor, version, data),
        event(start + 3, "publish", editor, version, dict(data, status="ok")),
    ]
    index.ingest(
        dict(user=editor, day=0, tasks=[dict(activity="Update review", events=events)])
    )
    return data


def reader(index, user, version, record, day=0, project="lab"):
    activity = event(94, "activity", user, 1, dict(project=project))
    read = event(95, "read", user, version, record)
    task = dict(task=1, time="10:00", activity="Review", events=[activity, read])
    window = [
        dict(user=user, day=i, date=f"2026-11-{10 + i}", tasks=[])
        for i in range(day + 1)
    ]
    window[-1]["tasks"].append(task)
    return Investigation(index, window), read


def test_readers_see_distinct_publication_heads_and_their_actual_authors():
    index = Publications()
    base = publish(index, 1, "first", "project", "lab")
    note = publish(index, 2, "second", "employee", "bob")
    publish(index, 3, "third", "employee", "carol")
    other, read = reader(index, "alice", 1, base)
    assert [row["employee"] for row in other.history_for(read)] == ["first"]
    owner, read = reader(index, "bob", 2, note)
    history = index.history(owner.window, read)
    assert [row["employee"] for row in history] == ["second", "first"]
    assert owner.history_for(read) == [history[0]]

    # Even a historical writer's open event must not reveal a private predecessor.
    shared = publish(index, 4, "fourth", "project", "lab", previous=note)
    other, read = reader(index, "alice", 4, shared)
    assert [row["employee"] for row in other.history_for(read)] == ["fourth"]
    assert "Review by second" not in json.dumps(index.history(other.window, read))
    stale, read = reader(index, "bob", 2, note)
    assert not stale.history_for(read)


@pytest.mark.parametrize(
    ("audience_type", "audience", "day"),
    [("employee", "carol", 0), ("project", "sales", 0), ("project", "lab", 4)],
)
def test_ineligible_or_expired_edition_is_never_returned(audience_type, audience, day):
    index = Publications()
    data = publish(index, 1, "editor", audience_type, audience)
    inv, read = reader(index, "alice", 1, data, day)
    assert not index.history(inv.window, read)
    assert not inv.history_for(read)
