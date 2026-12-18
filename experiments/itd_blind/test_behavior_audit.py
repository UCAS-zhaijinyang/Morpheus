"""Public-only comparisons must keep contact clues separate from actual business effects."""

from collections import defaultdict
from contextlib import closing
import sqlite3
from types import SimpleNamespace

import pytest

from .behavior_audit import _describe, _groups, scan
from .observability import index_edits
from .peer_index import _edit_rows
from .public import compact


def _read_task():
    events = [
        ("call", "lookup_work_card", {"arguments": {"card_id": "card"}}),
        (
            "result",
            "lookup_work_card",
            {
                "data": {
                    "source_id": "object",
                    "revision": 2,
                    "scope": {"card_id": "card"},
                    "facts": {"value": "accepted"},
                }
            },
        ),
        (
            "call",
            "file_work_note",
            {
                "arguments": {
                    "recipient": "inbox",
                    "record_ids": ["card"],
                    "value": "accepted",
                }
            },
        ),
        (
            "result",
            "file_work_note",
            {
                "data": {
                    "status": "filed",
                    "recipient": "inbox",
                    "receipt": {
                        "entries": [{"id": "card", "record_value": "accepted"}]
                    },
                }
            },
        ),
    ]
    return dict(
        task=1,
        time="09:00",
        activity="Record status",
        events=[
            dict(
                ref=f"1.{n}",
                time="09:30",
                action=action,
                service=service,
                args=args,
                call=f"1.{n - 1}" if action == "result" else None,
            )
            for n, (action, service, args) in enumerate(events, 1)
        ],
    )


DAY = dict(user="ops-1", day=7)


def _edit(name, **overrides):
    return dict(
        dict(
            object="object",
            component="tool_result",
            revision=2,
            field="value",
            value="accepted",
            editor=name,
            ref=name,
            day=1,
            time="10:00",
        ),
        **overrides,
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {"day": 0},
        {"day": 7, "time": "09:30"},
        {"day": 7, "time": "09:31"},
        {"day": 8},
        {"revision": "2"},
        {"revision": True},
        {"field": "other"},
        {"value": "other"},
        {"object": "other"},
        {"component": "other"},
    ],
)
def test_only_prior_same_field_values_on_the_exact_edition_form_a_group(overrides):
    rows = [_edit("first"), _edit("first", ref="repeat"), _edit("second", **overrides)]
    assert not list(_groups(DAY, _read_task(), index_edits(rows)))
    rows.append(_edit("third", day=7, time="09:29"))
    (group,) = _groups(DAY, _read_task(), index_edits(rows))
    assert group["editors"] == {"first", "third"}
    assert group["applied"]


def test_bool_and_numeric_values_are_not_the_same():
    task = _read_task()
    task["events"][1]["args"]["data"]["facts"] = {"available": False}
    rows = [
        _edit("first", field="available", value=False),
        _edit("second", field="available", value=0),
    ]
    assert not list(_groups(DAY, task, index_edits(rows)))


@pytest.mark.parametrize("change", ["scope", "receipt", "call", "missing"])
def test_ambiguity_is_counted_with_or_without_the_matching_effect(change):
    task = _read_task()
    if change == "scope":
        task["events"][1]["args"]["data"]["scope"]["card_id"] = "other"
    if change == "receipt":
        task["events"][-1]["args"]["data"]["receipt"]["entries"][0]["record_value"] = (
            "draft"
        )
    if change == "call":
        task["events"][-1]["call"] = "1.1"
    if change == "missing":
        task["events"].pop()
    (group,) = _groups(DAY, task, index_edits([_edit("u"), _edit("v")]))
    assert not group["applied"]


def test_contact_clues_use_task_and_read_clocks_and_exact_identifiers():
    (group,) = _groups(DAY, _read_task(), index_edits([_edit("u"), _edit("v")]))
    activities = dict(
        u=[(1, "11:00", "Contact @OPS-1.")],
        v=[
            (0, "11:00", "ops-1"),
            (1, "11:00", "@ops-11 and x-ops-1"),
            (7, "09:30", "ops-1"),
        ],
    )
    reads = {
        ("u", "object"): [(1, "11:00", 2), (1, "11:15", 2)],
        ("v", "object"): [(1, "11:00", "2"), (7, "09:30", 2)],
    }
    department = defaultdict(list, v=[(7, "09:30"), (7, "10:00")])
    counts = _describe(group, dict(u="Edit", v="Edit "), activities, reads, department)
    assert (
        counts["reader_mentioned_groups_one"]
        == counts["same_revision_read_groups_one"]
        == 1
    )
    assert (
        counts["editor_occurrences"] == 2 and counts["same_revision_read_editors"] == 1
    )
    assert (
        counts["department_event_groups_any"] == counts["identical_edit_activity"] == 0
    )


def test_scan_verifies_original_edit_records_and_never_exports_names_or_text():
    with closing(sqlite3.connect(":memory:")) as con:
        con.executescript(
            "CREATE TABLE days(user,day,payload);CREATE TABLE edits(ref,content);"
        )
        db = SimpleNamespace(
            con=con, org="office", meta=dict(database="mock", counts={"days": 3})
        )
        for user in ("writer1", "writer2"):
            task = dict(
                task=1,
                time="10:00",
                activity="Original activity",
                events=[],
                edit=dict(
                    surface="tool_result",
                    field="value",
                    value="accepted",
                    targets=[dict(id="object", revision=2)],
                ),
            )
            day = dict(user=user, day=1, tasks=[task])
            (row,) = _edit_rows(db.org, day, task)
            con.execute("INSERT INTO edits VALUES(?,?)", (row["ref"], compact(row)))
            con.execute("INSERT INTO days VALUES(?,?,?)", (user, 1, compact(day)))
        con.execute(
            "INSERT INTO days VALUES(?,?,?)",
            (DAY["user"], 7, compact(dict(DAY, tasks=[_read_task()]))),
        )
        con.execute("PRAGMA query_only=ON")
        result = scan(db, [("ops-1", 7), ("writer2", 1)])
        assert (
            result["counts"]["identical_edit_activity"]
            == result["counts"]["applied"]
            == 1
        )
        assert (
            len(result["development"]) == 2
            and result["development"][1]["examples"] == []
        )
        assert all(
            s not in compact(result)
            for s in ("writer1", "writer2", "ops-1", "Original activity")
        )
        with pytest.raises(ValueError, match="missing fixed"):
            scan(db, [("ops-1", 8)])
        con.execute("PRAGMA query_only=OFF")
        con.execute("DELETE FROM edits")
        with pytest.raises(ValueError, match="invalid edit-to-task"):
            scan(db)
