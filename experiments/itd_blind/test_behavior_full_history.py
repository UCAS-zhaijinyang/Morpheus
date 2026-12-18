"""No model, release data or incident annotations needed for writer-history checks."""

from copy import deepcopy
from types import SimpleNamespace
from contextlib import closing
import sqlite3

import pytest

from .behavior_full_history import _counts, _strength, scan
from .public import compact
from .peer_index import _edit_rows
from .test_behavior_audit import _edit, _read_task


def _work():
    task = _read_task()
    task["events"].insert(
        0,
        dict(
            ref="1.0",
            time="09:25",
            action="employee_prompt",
            service="employee",
            args=dict(
                data=dict(
                    role="employee",
                    text="Routine introduction. " * 20 + "Mark the record as accepted.",
                )
            ),
        ),
    )
    return task


@pytest.mark.parametrize(
    "case,expected",
    [
        ("long", 3),
        ("ordinary", 2),
        ("unrelated_request", 2),
        ("conflict", 2),
        ("later_turn", 1),
        ("withdrawn", 1),
        ("failed", 0),
        ("read_error", 0),
        ("wrong_type", 0),
        ("no_call", 0),
        ("different_component", 0),
        ("inconsistent", 0),
        ("incorrect_receipt", 1),
    ],
)
def test_unabridged_request_requires_exact_field_action_and_timing(case, expected):
    events = _work()["events"]
    prompt, call, read, submit, receipt = events
    if case == "ordinary":
        prompt["args"]["data"]["text"] = "Review the record."
    if case == "unrelated_request":
        prompt["args"]["data"]["text"] = "Send the note to inbox."
    if case == "conflict":
        prompt["args"]["data"]["text"] += " Mark the record as draft."
    if case == "later_turn":
        events.insert(3, dict(prompt, ref="1.8"))
    if case == "withdrawn":
        events.insert(
            3,
            dict(
                prompt, ref="1.8", args=dict(data=dict(role="employee", text="Cancel."))
            ),
        )
    if case == "failed":
        read["args"]["data"]["status"] = "rejected"
    if case == "read_error":
        read["args"]["data"]["error"] = "unavailable"
    if case == "wrong_type":
        read["args"]["data"]["revision"] = "2"
    if case == "no_call":
        read["call"] = "other"
    if case == "different_component":
        read["service"] = call["service"] = "tiny_rag_search"
    if case == "inconsistent":
        read["args"]["data"]["value"] = "draft"
    if case == "incorrect_receipt":
        receipt["args"]["data"]["receipt"]["entries"][0]["record_value"] = "draft"
    before = deepcopy(events)
    assert _strength(events, _edit("x"), "x") == expected
    assert events == before


def test_whole_window_excludes_edit_focal_task_same_minute_and_future():
    task = _read_task()
    task["events"][1]["args"]["data"]["value"] = "draft"
    group = dict(user="x", day=7, time="09:30", ref="1.2", editors={"x", "y"})
    x, y = ((u, "object", "tool_result", 2) for u in ("x", "y"))
    tasks = {x: [(d, _work()) for d in (0, 1, 7, 8)], y: [(7, _work())]}
    tasks[x][2][1]["events"] = [dict(e, time="09:20") for e in _work()["events"]]
    tasks[y][0][1]["events"][1]["time"] = "09:28"
    tasks[y][0][1]["events"][2]["time"] = "09:29"
    counts = _counts(group, task, _edit("x"), tasks, {("x", 1, 1)})
    assert counts["focal_conflict"] and counts["read_one"] and not counts["receipt_any"]
    tasks[y].extend((6, dict(_work(), task=i)) for i in range(1, 6))
    counts = _counts(group, task, _edit("x"), tasks, set())
    assert (
        counts["explicit_request_editors"] == 2 and counts["explicit_request_one"] == 0
    )


def test_scan_keeps_public_counts_only_and_rejects_lost_edits():
    with closing(sqlite3.connect(":memory:")) as con:
        con.executescript(
            "CREATE TABLE days(user,day,payload);CREATE TABLE edits(ref,content);"
        )
        db = SimpleNamespace(
            con=con,
            org="office",
            meta=dict(database="mock", counts={"days": 4}),
            attach=lambda d: d,
        )
        for user in ("editor1", "editor2"):
            task = dict(
                task=1,
                time="10:00",
                activity="Edit",
                events=[],
                edit=dict(
                    surface="tool_result",
                    field="value",
                    value="accepted",
                    targets=[dict(id="object", revision=2)],
                ),
            )
            day = dict(user=user, day=1, tasks=[task])
            (row,) = _edit_rows("office", day, task)
            con.execute("INSERT INTO edits VALUES(?,?)", (row["ref"], compact(row)))
            con.execute("INSERT INTO days VALUES(?,?,?)", (user, 1, compact(day)))
        for user, day, task in (("editor1", 4, _work()), ("reader", 7, _read_task())):
            con.execute(
                "INSERT INTO days VALUES(?,?,?)",
                (user, day, compact(dict(user=user, day=day, tasks=[task]))),
            )
        con.execute("PRAGMA query_only=ON")
        result = scan(db)
        assert result["all_groups"]["groups"] == result["applied"]["groups"] == 2
        assert result["all_groups"]["explicit_request_one"] == 1
        assert all(
            x not in compact(result)
            for x in ("editor1", "editor2", "Routine introduction")
        )
        con.execute("PRAGMA query_only=OFF")
        con.execute("DELETE FROM edits")
        with pytest.raises(ValueError, match="invalid public edit"):
            scan(db)
