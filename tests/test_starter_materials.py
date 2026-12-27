"""Initial material is usable through the business services before any execution."""

import csv
from io import StringIO

import pytest

from morpheus.enterprise.services import Company, INDUSTRIES, FILES
from morpheus.planning.entities import supporting_record


def office(industry, seed=17):
    return Company(
        industry,
        [
            dict(id="lead", head="lead", role="Manager", department="A"),
            dict(id="reader", role="Analyst", department="A"),
            dict(id="outside", department="B"),
        ],
        seed,
    )


def read(company, title, edition):
    asset = next(
        item
        for item in company.assets.values()
        if item.project == "P001" and item.title == f"{title} {edition}"
    )
    action = "query_table" if asset.kind == "table" else "read_file"
    result, _ = company.execute("reader", action, {"resource": asset.id}, "r1")
    assert result["status"] == "ok"
    if asset.kind == "table":
        rows = list(csv.DictReader(StringIO(result["content"])))
        assert {row["period"] for row in rows} == {"previous", "current"}
        assert all(None not in row and all(row.values()) for row in rows)
        assert len({row["sample"] for row in rows}) == 1
        return rows
    return result["content"]


@pytest.mark.parametrize("industry", INDUSTRIES)
def test_seeded_catalog_identity_and_scope(industry):
    company = office(industry)
    assert company.assets == office(industry).assets
    other = office(industry, seed=29)
    for title in INDUSTRIES[industry]["table"]:
        assert read(company, title, 1) != read(other, title, 1)
    assert len({a.content for a in company.assets.values()}) == 48
    company.portfolio = {"projects": {}}
    roster = [
        (kind, f"{title} {edition}", private, edition)
        for kind, titles in INDUSTRIES[industry].items()
        for private, title in zip((True, False), titles)
        for edition in (1, 2)
    ]
    for uid, (kind, title, private, edition) in zip(
        company.projects["P001"], roster, strict=True
    ):
        asset = company.assets[uid]
        assert (asset.kind, asset.title) == (kind, title)
        assert len(asset.content) > 60 and " / edition " not in asset.content
        assert asset.classification == (
            "restricted" if private else "internal" if edition == 2 else "public"
        )
        assert asset.retained == (private and kind in FILES and edition == 1)
        assert asset.protected == (edition == 2)
        assert asset.stage == {"config": "standard", "article": "project"}.get(
            kind, "open"
        )
        assert not company.access("outside", asset).view
        assert company.access("reader", asset).view
        if kind == "table":
            assert supporting_record(company, uid)["medium"] == "reference"
    assert not any(company.mail.values()) and not any(company.exports.values())


@pytest.mark.parametrize("edition", (1, 2))
def test_traffic_and_incident_have_the_same_observation_window(edition):
    company = office("internet")
    traffic = read(company, "Service traffic aggregates", edition)
    customers = read(company, "Customer activity records", edition)

    def key(r):
        return r["sample"], r["period"], r["window_utc"], r["service"]

    assert {key(row) for row in traffic} == {key(row) for row in customers}
    assert all(int(r["active_accounts"]) >= int(r["new_accounts"]) for r in customers)
    report = read(company, "Incident investigation", edition)
    row = next(
        r for r in traffic if r["period"] == "current" and r["service"] == "webhooks"
    )
    assert row["sample"] in report and row["window_utc"] in report
    assert f"{row['timeouts']} timeouts in {row['requests']} requests" in report
    assert f"{row['p95_ms']} ms" in report
    assert "T17" not in str(traffic)


@pytest.mark.parametrize("edition", (1, 2))
def test_finance_reports_can_be_checked_against_the_market_and_trades(edition):
    company = office("finance")
    quotes = read(company, "Daily market aggregates", edition)
    trades = read(company, "Transaction records", edition)
    market = {(r["sample"], r["period"], r["instrument"]): r for r in quotes}
    assert market.keys() == {
        (r["sample"], r["period"], r["instrument"]) for r in trades
    }
    trade = next(
        r for r in trades if r["period"] == "current" and r["instrument"] == "B24"
    )
    quote = market[trade["sample"], "current", "B24"]
    risk = read(company, "Portfolio risk report", edition)
    bulletin = read(company, "Market bulletin", edition)
    assert f"{trade['units']} units marked at USD {quote['close_usd']}" in risk
    assert f"{quote['yield_bp']} basis points" in bulletin
    assert "client" not in quotes[0] and "trade_id" not in quotes[0]


@pytest.mark.parametrize("edition", (1, 2))
def test_evaluation_partitions_cases_without_counting_pending_as_failed(edition):
    company = office("ai")
    rows = read(company, "Evaluation aggregates", edition)
    examples = read(company, "Training examples", edition)
    assert {r["sample"] for r in examples} == {r["sample"] for r in rows}
    assert {r["split"] for r in examples}.isdisjoint({r["split"] for r in rows})
    for r in rows:
        assert int(r["total"]) == int(r["scored"]) + int(r["pending"])
        assert 0 < int(r["passed"]) <= int(r["scored"])
    row = next(
        r for r in rows if r["period"] == "current" and r["split"] == "regression"
    )
    paper = read(company, "Unreleased research", edition)
    benchmark = read(company, "Published benchmarks", edition)
    assert f"{row['pending']} await scoring" in paper
    assert f"{row['passed']} passes among {row['scored']} scored" in benchmark
    assert "example_id" not in rows[0]


def test_review_counts_initial_gaps_by_activity_and_excludes_live_state(tmp_path):
    import json
    from scripts.check_matrix_calendar import material_coverage

    rows = [
        ("file", "Old note / P001 / edition 1"),
        ("report", "   "),
        ("table", "period,count"),
        ("table", "period,count\ncurrent,3"),
        ("task", ""),
    ]
    (tmp_path / "resources.json").write_text(
        json.dumps(
            [
                dict(id=i, kind=k, title="Old note", content=v)
                for i, (k, v) in enumerate(rows)
            ]
        )
    )
    (tmp_path / "agenda.jsonl").write_text(
        "".join(
            json.dumps(dict(resources=refs)) + "\n"
            for refs in ([0, 1], [1, 3], [2, 4], [3], [4])
        )
    )
    assert material_coverage(tmp_path) == dict(
        readable=4,
        missing=3,
        reasons=dict(empty=1, heading_only=1, no_tabular_sample=1),
        activities_with_gap=3,
        activities_only_gaps=1,
    )
