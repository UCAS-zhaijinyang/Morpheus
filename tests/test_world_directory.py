"""Staffing must not depend on event volume, expected outcomes, or a named account."""

from copy import deepcopy

from morpheus.simulation.company import load_config
from morpheus.world.directory import build


def test_default_directory_preserves_named_roles_and_teams():
    config = load_config()
    initial = deepcopy(config)
    staff = build(config)
    org = config["organization"]
    assert config == initial and staff.keys() == org["people"].keys()
    for uid, person in staff.items():
        profile = org["people"][uid]
        assert person["teams"] == tuple(
            p["team"] for p in org["projects"][:3] if uid in p["members"]
        )
        assert person["department"] == org["combined"].get(
            profile["department"], profile["department"]
        )
        assert person["developer"] == profile.get("developer", False)
        assert person["scope"] and person["style"]
        assert all(person[k] == profile[k] for k in ("function", "role", "duty", "skills"))


def test_expansion_divides_specialist_responsibilities_and_keeps_grants_separate():
    config = load_config()
    config["enterprise"].update(employees=30, departments=5, projects=5)
    staff = build(config)
    assert len(staff) == 30 and len({p["department"] for p in staff.values()}) == 5
    extra = staff.keys() - config["organization"]["people"].keys()
    assert extra.isdisjoint(config["harness"]["publishers"])
    for uid in extra:
        person = staff[uid]
        assert len(person["teams"]) == 1
        team = person["teams"][0]
        peers = [
            other
            for other in staff.values()
            if team in other["teams"] and person["function"] == other["function"]
        ]
        assert len(peers) > 1
        assert len({p["scope"] for p in peers}) == len(peers)
        assert any(p["duty"] != person["duty"] for p in peers)


def test_directory_respects_configured_identifiers_and_is_independent_of_workload():
    config = load_config()
    config["enterprise"]["employees"] = 20
    org = config["organization"]
    org["projects"][0]["team"] = "staff-01"
    staff = build(config)
    assert "staff-01" not in staff and len(staff) == 20
    config["world"] = {"cases": 1000}
    org["people"] = dict(reversed(org["people"].items()))
    assert build(config) == staff
    config["enterprise"]["seed"] += 1
    assert build(config) != staff


def test_adding_incident_specialists_allocates_real_case_partitions():
    from contextlib import closing
    import sqlite3
    from morpheus.simulation import company

    config = load_config(company.INCIDENT)
    config["enterprise"]["employees"] = 30
    config["world"]["cases"] = 30
    with closing(sqlite3.connect(":memory:")) as db:
        company.generate(db, config)
        assert not db.execute("""SELECT uid FROM responsibility r
            WHERE function IN ('monitoring','customer') AND NOT EXISTS
            (SELECT 1 FROM case_member m WHERE m.uid=r.uid)""").fetchall()
