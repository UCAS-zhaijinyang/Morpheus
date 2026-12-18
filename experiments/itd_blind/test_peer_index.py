"""Exercise both public-only backends without runtime data or model credentials."""

from copy import deepcopy
import sqlite3
from types import SimpleNamespace

import pytest

from .peer_index import PeerIndex, get_index
from .public import compact, date_for, digest

OBJ = "guide/operations"
ORG = "case"
ROLE = dict(
    abbr="ops", department="Operations", role="Coordinator", responsibilities=["Notes"]
)
USER = "ops-1"
PEER = "ops-2"


def edit_row(day):
    return dict(
        ref="W" + digest([ORG, PEER, day, 1, OBJ])[:14],
        editor=PEER,
        day=day,
        time="10:00",
        object=OBJ,
        revision=1,
        component="skill",
        field="available",
        value=False,
    )


def writer(day):
    edit = dict(
        surface="skill",
        field="available",
        value=False,
        targets=[dict(id=OBJ, revision=1), dict(id="other", revision="A")],
    )
    return dict(
        day=day,
        date=date_for(day),
        user=PEER,
        tasks=[
            dict(task=1, time="10:00", activity="Edit the guide", edit=edit, events=[])
        ],
    )


def event(num, time, action, data, **kw):
    return dict(
        ref=f"1.{num}",
        time=time,
        action=action,
        service="manual",
        args={"data": data},
        **kw,
    )


def reader(day):
    data = dict(source_id=OBJ, revision=1)
    task = dict(
        task=1,
        time="10:00",
        activity="Read",
        events=[
            event(1, "10:01", "call", data),
            event(2, "10:02", "result", data, call="1.1"),
            event(3, "10:03", "call", {}),
            event(
                4,
                "10:04",
                "result",
                dict(
                    documents=[
                        dict(document_id=OBJ, revision="1"),
                        dict(document_id=OBJ, revision=True),
                        dict(document_id=OBJ, revision=1.0),
                        dict(document_id=OBJ, revision=None),
                    ],
                    records=[data, dict(source_id="other", revision="A")],
                ),
                call="1.3",
            ),
            event(
                5,
                "10:05",
                "memory_written",
                dict(record=dict(source_id="memory", revision=1)),
            ),
            event(6, "10:06", "output", dict(text="FUTURE")),
        ],
        email=[
            dict(sim_timestamp="10:01", content="seen"),
            dict(sim_timestamp="10:06", content="FUTURE"),
            dict(content="FUTURE"),
        ],
        logon=[dict(sim_timestamp="10:05"), dict(sim_timestamp="10:07", id="FUTURE")],
    )
    closed = dict(task=2, time="10:06", activity="FUTURE", events=[])
    return dict(day=day, date=date_for(day), user=USER, tasks=[closed, task])


class Fixture:
    def __init__(self):
        self.org = ORG
        self.meta = dict(roles=[deepcopy(ROLE), dict(ROLE, abbr="ops2")])
        self.days = [d for n in reversed(range(10)) for d in (writer(n), reader(n))]
        self.calls = 0

    def iter_days(self):
        self.calls += 1
        yield from self.days

    @staticmethod
    def attach(day):
        if day["user"] == USER:
            for t in day["tasks"]:
                t["business_events"] = [
                    dict(time="09:45"),
                    dict(time="11:00", description="FUTURE"),
                ]
        return day


@pytest.fixture(params=("memory", "sqlite"))
def db(request):
    fixture = Fixture()
    if request.param == "memory":
        yield fixture
        return
    con = sqlite3.connect(":memory:")
    try:
        con.execute("CREATE TABLE days(user, day, payload, PRIMARY KEY(user, day))")
        con.executemany(
            "INSERT INTO days VALUES(?,?,?)",
            [(d["user"], d["day"], compact(d)) for d in fixture.days],
        )
        con.execute("PRAGMA query_only = ON")
        queries = []
        con.set_trace_callback(queries.append)
        yield SimpleNamespace(
            con=con,
            meta=dict(fixture.meta, org=ORG),
            attach=fixture.attach,
            queries=queries,
        )
        assert con.total_changes == len(fixture.days)
        assert all(q.startswith("SELECT ") for q in queries)
    finally:
        con.close()


def test_cache_and_typed_reads_are_independent_of_access_order(db):
    idx = get_index(db)
    assert get_index(db) is idx
    assert get_index(Fixture()) is not idx
    assert idx.role(PEER) == ROLE
    if hasattr(db, "con"):
        assert "SELECT payload FROM days" not in db.queries
    rows = idx.interactions(OBJ, 1, 8, "10:04")
    assert len(rows) == 6 * 3 + 2
    assert [r["day"] for r in rows] == sorted(r["day"] for r in rows)
    assert rows[0] == dict(
        user=PEER,
        day=2,
        time="10:00",
        task=1,
        ref=edit_row(2)["ref"],
        operation="edit",
        service="skill",
        object=OBJ,
        revision=1,
    )
    assert rows[-1] == dict(
        user=USER,
        day=8,
        time="10:02",
        task=1,
        ref="1.2",
        operation="read",
        service="manual",
        object=OBJ,
        revision=1,
    )
    rows[0]["user"] = "mutated"
    assert idx.interactions(OBJ, 1, 8, "10:04")[0]["user"] == PEER
    assert [r["ref"] for r in idx.interactions(OBJ, "1", 8, "24:00")] == ["1.4"] * 7
    assert [r["ref"] for r in idx.interactions(OBJ, 1, 0, "24:00")] == [
        edit_row(0)["ref"],
        "1.2",
        "1.4",
    ]
    assert not idx.interactions(OBJ, 1, 0, "10:00")
    assert not idx.interactions(OBJ.upper(), 1, 8, "10:04")
    assert len(idx.interactions("other", "A", 0, "24:00")) == 2
    assert idx.interactions("memory", 1, 0, "10:06")[0]["operation"] == "edit"
    for rev in (None, True, 1.0, "", [], {}):
        assert not idx.interactions(OBJ, rev, 0, "24:00")
    if hasattr(db, "con"):
        assert db.queries.count("SELECT payload FROM days") == 1
    else:
        assert db.calls == 1


def test_edit_is_bound_to_every_field_of_one_record(db):
    idx = get_index(db)
    row = edit_row(8)
    original = writer(8)["tasks"][0]
    assert idx.edit_task(row) == original
    returned = idx.edit_task(row)
    returned["edit"]["targets"][0]["revision"] = 9
    assert idx.edit_task(row) == original
    assert idx.edit_task(dict(row, extra="invalid")) is None
    for key, value in dict(
        ref=edit_row(7)["ref"],
        editor=USER,
        day=7,
        time="10:01",
        object="other",
        revision=True,
        component="tool",
        field="disabled",
        value=0,
    ).items():
        assert idx.edit_task(dict(row, **{key: value})) is None
        assert idx.edit_task({k: v for k, v in row.items() if k != key}) is None
    assert idx.edit_task(dict(row, revision="1")) is None
    assert idx.edit_task(dict(row, value=float("nan"))) is None
    assert idx.edit_task(dict(row, value={"a"})) is None
    assert idx.edit_task(None) is None


def test_roles_reject_partial_or_unknown_accounts_and_aliases(db):
    idx = get_index(db)
    assert idx.role(PEER) == ROLE
    idx.role(PEER)["responsibilities"].clear()
    assert idx.role(PEER) == ROLE
    for employee in ("ops", "ops-99", "OPS-1", "ops-1-extra", None, []):
        assert idx.role(employee) is None


def test_duplicate_ambiguity_and_wrong_corpus_fail_closed():
    db = Fixture()
    db.meta["roles"].append(dict(ROLE, department="Other"))
    db.days[0]["tasks"][0]["edit"]["targets"].append(dict(id=OBJ, revision=1))
    idx = PeerIndex(db)
    assert idx.role(PEER) is None
    assert idx.edit_task(edit_row(9)) is None
    db.org = "elsewhere"
    assert PeerIndex(db).edit_task(edit_row(8)) is None
    db.days.append(writer(8))
    with pytest.raises(ValueError, match="duplicate"):
        PeerIndex(db)


def test_historical_queries_cut_each_clock_and_do_not_mutate_source(db):
    idx = get_index(db)
    days = idx.timeline(USER, -10, 8, "10:06")
    assert [d["day"] for d in days] == list(range(2, 9))
    assert [t["task"] for t in days[0]["tasks"]] == [1, 2]
    assert "FUTURE" not in compact(days[-1])
    (task,) = days[-1]["tasks"]
    assert len(task["events"]) == 5
    assert task["email"] == [dict(sim_timestamp="10:01", content="seen")]
    assert task["logon"] == [dict(sim_timestamp="10:05")]
    assert task["business_events"] == [dict(time="09:45")]
    task["events"].clear()
    assert len(idx.timeline(USER, 8, 8, "10:06")[0]["tasks"][0]["events"]) == 5
    assert len(idx.timeline(USER, 8, 8, "24:00")[0]["tasks"]) == 2
    assert not idx.timeline(USER, 8, 8, "10:00")
    assert not idx.timeline(USER, 9, 8, "24:00")
    assert not idx.timeline("ops-3", 0, 8, "24:00")
    if hasattr(db, "days"):
        assert all("business_events" not in t for d in db.days for t in d["tasks"])


@pytest.mark.parametrize(
    "day,before", [(True, "10:00"), (-1, "10:00"), (0, "24:01"), (0, "9:00"), (0, None)]
)
def test_invalid_times_never_broaden_a_query(day, before):
    idx = get_index(Fixture())
    with pytest.raises(ValueError):
        idx.timeline(USER, 0, day, before)
    with pytest.raises(ValueError):
        idx.interactions(OBJ, 1, day, before)
