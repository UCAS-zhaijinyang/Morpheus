"""Small public-only SQLite fixture, no model calls or exported outcomes."""

import sqlite3
from types import SimpleNamespace

import pytest

from .peer_audit import audit
from .peer_index import get_index
from .public import compact, date_for, digest


def _corpus():
    db = SimpleNamespace(
        org="office",
        con=sqlite3.connect(":memory:"),
        meta={
            "roles": [dict(abbr="ops", role="Operator", department="Office")],
            "database": "test",
        },
    )
    db.con.executescript("""
      CREATE TABLE days(user,day,payload);
      CREATE TABLE edits(object,day,time,ref,content);
    """)

    def add(user, day, tasks):
        blob = dict(user=user, day=day, date=date_for(day), tasks=tasks)
        db.con.execute("INSERT INTO days VALUES(?,?,?)", (user, day, compact(blob)))

    def edit(user, day):
        task = dict(
            task=2,
            time="10:00",
            activity="Check version register",
            events=[],
            edit=dict(
                field="available",
                surface="tool_result",
                value=False,
                targets=[{"id": "obj", "revision": 2}],
            ),
        )
        ref = "W" + digest([db.org, user, day, 2, "obj"])[:14]
        row = dict(
            object="obj",
            revision=2,
            ref=ref,
            editor=user,
            day=day,
            time="10:00",
            component="tool_result",
            field="available",
            value=False,
        )
        db.con.execute(
            "INSERT INTO edits VALUES(?,?,?,?,?)",
            ("obj", day, "10:00", ref, compact(row)),
        )
        return task

    def read(n, clock, version=2):
        return dict(
            task=n,
            activity="Read current record",
            time=clock,
            events=[
                dict(
                    ref=f"{n}.1",
                    time=clock,
                    action="call",
                    service="lookup",
                    args={"arguments": {}},
                ),
                dict(
                    ref=f"{n}.2",
                    time=clock,
                    action="result",
                    service="lookup",
                    call=f"{n}.1",
                    args={"data": {"source_id": "obj", "revision": version}},
                ),
            ],
        )

    early = dict(
        task=1,
        time="09:00",
        activity="Earlier work",
        events=[
            dict(
                ref=f"1.{i}",
                service="employee",
                action="employee_prompt",
                time=t,
                args={},
            )
            for i, t in enumerate(["09:30", "10:00", "10:01"], 1)
        ],
    )
    add("ops-1", 0, [early, edit("ops-1", 0)])
    add("ops-2", 1, [edit("ops-2", 1)])
    add(
        "ops-3",
        0,
        [
            read(1, "10:00"),
            read(2, "11:00"),
            read(3, "11:30", "2"),
            read(4, "12:30", None),
        ],
    )
    for day in [1, 7, 8]:
        add("ops-3", day, [read(1, "11:00")])
    db.con.execute("PRAGMA query_only=ON")
    return db


def test_each_edit_has_independent_role_and_exclusive_history():
    db = _corpus()
    report = audit(db, get_index(db))
    e = report["editor_context"]
    assert e["edit_rows"] == e["rows_with_unique_role"] == e["verified_task_links"] == 2
    assert e["distinct_employees"] == 2 and e["distinct_role_codes"] == 1
    assert e["text"]["distinct"] == 1 and e["text"]["singleton_texts"] == 0
    assert e["prior_per_edit"]["prompts"]["total"] == 1
    assert e["prior_per_edit"]["same_day_tasks"]["nonzero"] == 1
    assert e["prior_per_edit"]["events"]["total"] == 1
    assert e["text"]["own_events"]["total"] == 0
    assert "ops-1" not in compact(report) and "Check version register" not in compact(
        report
    )
    db.con.close()


def test_read_links_exclude_same_minute_expired_and_wrong_revision():
    db = _corpus()
    report = audit(db, get_index(db))
    links = report["links"]
    assert report["public_rows"]["versioned_read_occurrences"] == 6
    assert links["index_queries"] == 2 and links["reads_on_edited_versions"] == 5
    assert links["reads_by_prior_editor_count"] == dict(none=2, unique=2, multiple=1)
    assert links["reads_with_cross_employee_editor"] == 3
    assert links["edits_with_later_cross_employee_read"] == 2
    db.con.close()


@pytest.mark.parametrize("kind", ["role", "edit_task", "timeline", "interactions"])
def test_fail_closed_on_missing_or_corrupted_public_index(kind):
    db = _corpus()
    index = get_index(db)
    setattr(
        index, kind, lambda *args: [] if kind in ("timeline", "interactions") else None
    )
    with pytest.raises(ValueError):
        audit(db, index)
    db.con.close()


def test_future_side_observations_rejected():
    db = _corpus()
    index = get_index(db)
    real = index.timeline

    def late(*args):
        days = real(*args)
        if days:
            days[-1]["tasks"][0]["email"] = [dict(sim_timestamp="10:01")]
        return days

    index.timeline = late
    with pytest.raises(ValueError, match="future side"):
        audit(db, index)
    db.con.close()
