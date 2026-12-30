"""Source access, versioning and ongoing cases are independent of downstream decisions."""

from contextlib import closing
from copy import deepcopy
import sqlite3

import pytest

from morpheus.simulation import company
from morpheus.simulation.snapshot import employee_view, fingerprint, read_material
from morpheus.simulation.storage import set_clock
from morpheus.world import arrivals, business_sources, provenance


@pytest.fixture
def office():
    cfg = company.load_config(company.ENTERPRISE)
    with closing(sqlite3.connect(":memory:")) as db:
        company.generate(db, cfg)
        yield db, cfg


def test_sources_have_no_side_effects_and_preserve_calendar_prefixes(office):
    db, cfg = office
    before = fingerprint(db)
    calendar = arrivals.schedule(cfg["growth"], 100, ongoing_from=6)
    snapshot = deepcopy(calendar)
    assert not business_sources.schedule(db, calendar, None, 30)
    for first in (1, 6, 10, 13, 30):
        rows = business_sources.schedule(db, calendar, first, 100)
        assert all(
            r["round"] == 1 and r["day"] >= first and r["key"].startswith("evidence/") for r in rows
        )
        for cut in (1, 5, 8, 9, 10, 13, 24, 30, 57):
            early = arrivals.schedule(cfg["growth"], cut, ongoing_from=6)
            assert business_sources.schedule(db, early, first, cut) == [
                r for r in rows if r["day"] <= cut
            ]
    assert fingerprint(db) == before and calendar == snapshot
    with pytest.raises(ValueError):
        business_sources.schedule(db, calendar, False, 30)


def test_tenant_terms_follow_scope_without_renewing_on_every_revision(office):
    db, cfg = office
    calendar = arrivals.schedule(cfg["growth"], 30, ongoing_from=6)
    rows = business_sources.schedule(db, calendar, 1, 30)
    arrivals.validate(
        dict(cfg, growth={"events": calendar + rows}), {"brief", "continuity", "release"}
    )
    for week, (tenant, code) in enumerate(
        [
            ("锦川", "GW-DP"),
            ("云浦", "GW-PATH"),
            ("南麓", "GW-COUNT"),
            ("星岸", "GW-SCOPE"),
            ("锦川", "GW-DP"),
        ],
        start=1,
    ):
        initial, revised = [r for r in rows if r["key"] == f"evidence/question-{week}"]
        start = 5 * week + 3
        assert (initial["day"], revised["day"]) == (start, start + 2)
        assert "来信未限定区域" in initial["body"]
        assert revised["body"] == initial["body"].replace(
            "来信未限定区域", "本次咨询已限定华东企业接入点"
        )
        for term in (
            tenant,
            code,
            f"CS-{100 + week}-OUT",
            "pleng-3",
            "sre-3",
            "supops-1",
            "内部引用",
            "企业常设披露制度",
            f"第 {start} 工作日起至第 {start + 14} 工作日有效",
        ):
            assert term in initial["body"]
        assert not any(term in initial["body"] for term in ("已审核", "已签发", "已发送", "已交付"))


def test_snapshot_upgrade_exposes_existing_case_and_new_inquiry_without_backfilling(office):
    db, cfg = office
    calendar = arrivals.schedule(cfg["growth"], 15, ongoing_from=6)
    sources = business_sources.schedule(db, calendar, 13, 15)
    assert [row["day"] for row in sources] == [13] * 5 + [15]
    assert set(r["project"] for r in sources) == {"brief", "release", "continuity"}
    arrivals.install(db)
    provenance.install(db)
    for day in range(1, 16):
        for turn, minute in [(1, 540), (2, 750)]:
            set_clock(db, day, minute)
            arrivals.advance(db, calendar + sources, day, turn)
        if day == 12:
            assert not db.execute(
                "select 1 from business_publication where stream like 'evidence/%'"
            ).fetchone()
        if day == 13:
            current = dict(
                db.execute(
                    "select stream,ref from business_publication where stream like 'evidence/%'"
                )
            )
            old = current["evidence/question-1"]
            assert "本次咨询已限定华东" in read_material(db, "t1sup-5", old)
            before = current["evidence/question-2"]
            assert "来信未限定" in read_material(db, "pleng-3", before)
            with pytest.raises(PermissionError):
                read_material(db, "beng-6", before)
            with pytest.raises(PermissionError):
                read_material(db, "t1sup-5", current["evidence/billing-contract"])
            assert "Gitea" in read_material(db, "beng-6", current["evidence/billing-contract"])
            assert "逐节点原始探针" in read_material(
                db, "sre-3", current["evidence/gateway-observation"]
            )
    revised = before.split("@")[0] + "@2"
    assert "本次咨询已限定华东" in read_material(db, "pleng-3", revised)
    assert before not in employee_view(db, "pleng-3")["readable"]
    assert revised in employee_view(db, "pleng-3")["readable"]
    assert arrivals.contacts(db)["reader_versions"] == 0


def test_missing_context_or_permissions_do_not_invent_sources(office):
    db, cfg = office
    calendar = arrivals.schedule(cfg["growth"], 10, ongoing_from=6)
    assert not business_sources.schedule(db, [], 1, 10)
    custom = next(r for r in calendar if r["key"] == "calendar/question-1")
    assert not business_sources.schedule(db, [dict(custom, body="与网关无关的另一需求")], 1, 10)
    db.execute("delete from account where service='Gitea' and uid='beng-6'")
    db.execute("delete from group_member where team='brief' and uid='pleng-3'")
    rows = business_sources.schedule(db, calendar, 1, 10)
    assert rows and not any(r["project"] == "release" or "pleng-3" in r["body"] for r in rows)
    assert all("question-" not in r["key"] for r in rows)
