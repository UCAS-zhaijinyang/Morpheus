"""The external calendar may change the evidence available to staff, never their assignments."""

from contextlib import closing
from copy import deepcopy
import sqlite3

import pytest

from morpheus.simulation import company
from morpheus.simulation.snapshot import employee_view, read_material
from morpheus.simulation.storage import set_clock
from morpheus.world import arrivals, provenance


def _growth():
    return company.load_config(company.ENTERPRISE)["growth"]


def test_calendar_is_opt_in_stable_across_boundaries_and_never_backfills():
    growth = _growth()
    baseline = deepcopy(growth["events"])
    assert arrivals.schedule(growth, 30) == baseline
    assert arrivals.schedule(growth, 3) == [x for x in baseline if x["day"] <= 3]
    assert arrivals.schedule(growth, 5, ongoing_from=1) == baseline
    long = arrivals.schedule(growth, 100, ongoing_from=6)
    assert growth["events"] == baseline
    assert arrivals.schedule(growth, 100, ongoing_from=1) == long
    assert [(r["day"], r["round"]) for r in long] == sorted((r["day"], r["round"]) for r in long)
    for cut in (5, 6, 8, 9, 10, 25, 30, 78):
        assert arrivals.schedule(growth, cut, ongoing_from=6) == [
            r for r in long if r["day"] <= cut
        ]
        assert arrivals.schedule(growth, 100, ongoing_from=cut + 1) == baseline + [
            r for r in long if r["day"] > cut
        ]
    for start in range(6, 101, 5):
        week = [r for r in long if start <= r["day"] < start + 5]
        assert {r["project"] for r in week} == {"release", "continuity", "brief"}
        assert all(set(r) == set(baseline[0]) and r["round"] == 1 for r in week)
        assert not any(r["key"].startswith("reply/") for r in week)
    assert len({r["body"] for r in long}) == len(long)
    imports = [r["key"] for r in long if r["key"].startswith("calendar/billing-import-")]
    assert len(set(imports)) == len(imports) == 19


@pytest.mark.parametrize("start", [0, -1, True, "6"])
def test_bad_calendar_boundary(start):
    with pytest.raises(ValueError, match="calendar boundary"):
        arrivals.schedule(_growth(), 10, ongoing_from=start)


def test_configured_stream_wins_without_rewriting_or_reordering_existing_events():
    growth = _growth()
    scheduled = arrivals.schedule(growth, 10, ongoing_from=6)
    enquiry = next(r for r in scheduled if r["day"] == 8)
    first = dict(enquiry, body="客户自行提供的问题")
    other = dict(first, key="another", body="独立事件")
    growth["events"].extend([other, first])
    rows = arrivals.schedule(growth, 10, ongoing_from=6)
    assert [r for r in rows if r["day"] == 8] == [other, first]
    assert [r for r in rows if r["key"] == first["key"]] == [first]


def test_calendar_uses_real_publications_scoped_notices_and_version_history():
    cfg = company.load_config(company.ENTERPRISE)
    schedule = arrivals.schedule(cfg["growth"], 10, ongoing_from=6)
    arrivals.validate(dict(cfg, growth={"events": schedule}), {"release", "continuity", "brief"})
    with closing(sqlite3.connect(":memory:")) as db:
        company.generate(db, cfg)
        arrivals.install(db)
        provenance.install(db)
        for day in range(1, 11):
            for turn, minute in ((1, 540), (2, 750)):
                set_clock(db, day, minute)
                arrivals.advance(db, schedule, day, turn)
                if day == 6 and turn == 1:
                    [new] = arrivals.notices(db, "beng-6", day, turn)
                    assert "AC17-B02" in read_material(db, "beng-6", new["ref"])
                    assert not arrivals.notices(db, "sre-3", day, turn)
                    with pytest.raises(PermissionError):
                        read_material(db, "sre-3", new["ref"])
                if day == 8 and turn == 1:
                    [new] = arrivals.notices(db, "t1sup-5", day, turn)
                    original = new["ref"]
                    updated = original.split("@")[0] + "@2"
                    with pytest.raises(PermissionError):
                        read_material(db, "t1sup-5", updated)
                if day == 10 and turn == 1:
                    [new] = arrivals.notices(db, "t1sup-5", day, turn)
                    assert new["ref"] == updated
                    assert "按区域汇总" in read_material(db, "t1sup-5", updated)
                    assert "按区域汇总" not in read_material(db, "t1sup-5", original)
                    assert original not in employee_view(db, "t1sup-5")["readable"]
                    assert updated in employee_view(db, "t1sup-5")["readable"]
        assert arrivals.summary(db) == dict(published=14, streams=10, revisions=4)
        assert arrivals.contacts(db)["reader_versions"] == 0
