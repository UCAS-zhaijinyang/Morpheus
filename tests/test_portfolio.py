"""The matrix organization is a deterministic planning input, never an ACL."""

from copy import deepcopy
import json

import pytest

from morpheus.enterprise.services import Company, INDUSTRIES
from morpheus.planning.portfolio import build_portfolio
from morpheus.planning.workplace import CATALOG, setup_materials


def _company(industry, seed=17, reverse=False):
    departments = sorted(CATALOG[industry])
    profiles = [
        dict(
            id=f"e{i:03}",
            department=departments[i % len(departments)],
            role="Team Lead" if i < len(departments) else "Analyst",
        )
        for i in range(100)
    ]
    company = Company(industry, profiles[::-1] if reverse else profiles, seed)
    setup_materials(company)
    return company


@pytest.mark.parametrize("industry", INDUSTRIES)
def test_matrix_is_reproducible_and_does_not_grant_access(industry):
    company = _company(industry)
    company.people["e000"].update(
        application={"opaque": "private-sentinel"},
        personality="private-sentinel",
        attack_label="private-sentinel",
    )
    before = deepcopy(vars(company))
    portfolio = build_portfolio(company)
    assert vars(company) == before
    assert "private-sentinel" not in json.dumps(portfolio)
    assert portfolio == build_portfolio(_company(industry, reverse=True))
    assert portfolio != build_portfolio(_company(industry, seed=18))
    assert set(portfolio["employees"]) == set(company.people)
    assert len(portfolio["projects"]) == 8
    covered = set()
    employees = portfolio["employees"]
    for pid, project in portfolio["projects"].items():
        members = project["members"]
        assert len(members) == len(set(members))
        covered.update(members)
        assert len(project["departments"]) == 3
        assert {employees[u]["department"] for u in members} == set(
            project["departments"]
        )
        assert project["title"] and project["goal"] and project["deliverable"]
        assert len(set(project["stages"])) == 5
        assert [a["kind"] for a in project["materials"]] == [
            "report",
            "article",
            "table",
            "file",
        ]
        assert not project["materials"][0]["protected"]
        assert all(
            a["classification"] == "internal" and a["content"]
            for a in project["materials"]
        )
        assert len(project["materials"][2]["content"].splitlines()) == 4
        assert employees[members[0]]["assignments"][pid]["role"] == "coordinator"
        roles = [employees[u]["assignments"][pid]["role"] for u in members]
        assert roles.count("coordinator") == 1 and "reviewer" in roles
    assert covered == set(employees)
    assert any(len(p["projects"]) > 1 for p in employees.values())
    for user, person in employees.items():
        assert 1 <= len(person["projects"]) <= 3
        assert set(person["projects"]) == set(person["assignments"])
        assert person["skills"] and person["work_habit"]
        assert person["review_preference"] and person["delegation_preference"]
        assert person["department"] == company.people[user]["department"]
        assert person["role"] == company.people[user]["role"]
        for pid, assignment in person["assignments"].items():
            project = portfolio["projects"][pid]
            assert user in project["members"]
            assert (
                assignment["responsibility"]
                == project["responsibilities"][person["department"]]
            )
            assert set(assignment["collaborators"]) < set(project["members"])
            assert {
                employees[peer]["department"] for peer in assignment["collaborators"]
            } == set(project["departments"]) - {person["department"]}


def test_partial_roster_has_no_invented_departments_or_peers():
    profiles = [dict(id="a", department="engineering")]
    solo = build_portfolio(Company("internet", profiles))
    assert solo["projects"] == {}
    assert solo["employees"]["a"]["assignments"] == {}
    profiles.append(dict(id="b", department="quality assurance"))
    pair = build_portfolio(Company("internet", profiles))
    assert set(pair["projects"]) == {"X001"}
    assert pair["projects"]["X001"]["members"] == ["a", "b"]
    assert pair["employees"]["b"]["assignments"]["X001"]["collaborators"] == ["a"]
