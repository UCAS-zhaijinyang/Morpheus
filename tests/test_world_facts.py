from contextlib import closing
import sqlite3

import pytest

from morpheus.simulation import company
from morpheus.world import facts


def generate(cases=4, employees=8, conditions=("A", "B", "C", "D")):
    config = company.load_config(company.INCIDENT)
    config["world"].update(cases=cases, conditions=list(conditions))
    config["enterprise"]["employees"] = employees
    with closing(sqlite3.connect(":memory:")) as db:
        assert company.generate(db, config)["business_cases"] == cases
        return facts.cases(db)


def test_business_population_and_disclosure_are_independent():
    initial = generate()
    assert initial == generate(employees=30)
    assert initial == generate(cases=12)[:4]
    assert {row["regime"] for row in initial} == set("ABCD")

    def strip(r):
        return {k: v for k, v in r.items() if k != "regime"}

    for k in "ABCD":
        assert list(map(strip, initial)) == list(map(strip, generate(conditions=[k])))


def test_route_at_feedback_time_and_overlapping_intervals():
    with closing(sqlite3.connect(":memory:")) as db:
        company.generate(db, company.load_config(company.INCIDENT))
        for row in facts.cases(db):
            assert row["valid_from"] <= row["occurred"] < row["valid_until"]
            now = db.execute(
                "SELECT node FROM deployment WHERE tenant=? AND valid_from<=0 AND valid_until>0",
                (row["tenant"],),
            ).fetchone()[0]
            assert now != row["served_by"]
            assert row["affected"] == (row["alarm_node"] == row["served_by"])
        db.execute("UPDATE deployment SET valid_until=500 WHERE valid_until=-120")
        with pytest.raises(ValueError, match="overlapping"):
            facts.audit(db)


@pytest.mark.parametrize(
    "patch",
    [
        {"cases": True},
        {"cases": 0},
        {"conditions": []},
        {"conditions": ["X"]},
        {"correction_day": 1},
    ],
)
def test_invalid_world_rejected(patch):
    config = company.load_config(company.INCIDENT)
    config["world"].update(patch)
    with pytest.raises(ValueError, match="business world"):
        company.validate(config)
