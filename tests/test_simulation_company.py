"""The company snapshot contains facts and authorities, independent of employee action choices."""

from contextlib import closing
import sqlite3

import pytest

from morpheus.simulation import company, releases
from morpheus.simulation.snapshot import employee_view, read_material


@pytest.fixture
def db():
    with closing(sqlite3.connect(":memory:")) as conn:
        company.generate(conn, company.load_config())
        yield conn


@pytest.mark.parametrize("n,departments,projects", [(8, 4, 3), (20, 5, 4), (30, 5, 5)])
def test_reproducible_roster_and_initial_state(tmp_path, n, departments, projects):
    c = company.load_config()
    c["enterprise"].update(employees=n, departments=departments, projects=projects)
    folder = tmp_path / "tenant"
    info = company.create_company(folder, c)
    assert info == company.verify_company(folder)
    assert info["employees"] == info["accounts"]["Harness"] == n
    assert len(info["projects"]) == projects and info["departments"] == departments
    assert len(info["maintainers"]) == 2
    assert info["initial_materials"] >= projects
    with closing(sqlite3.connect(folder / "day0.sqlite3")) as conn:
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
        assert conn.execute("SELECT COUNT(DISTINCT employee) FROM reader").fetchone() == (n,)
        assert conn.execute("SELECT COUNT(DISTINCT employee) FROM collaborator").fetchone() == (n,)
        conn.execute("DELETE FROM reader WHERE rowid=1")
        conn.commit()
        with pytest.raises(ValueError, match="reader"):
            company.audit(conn, c)
    with pytest.raises(ValueError, match="snapshot mismatch"):
        company.verify_company(folder)


def test_no_prescribed_future_events_or_hidden_grants(db):
    tables = {t for (t,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert not {"milestone", "pending_event", "need", "journal", "authority", "work_item"} & tables
    for table in ("harness_delegation", "chat", "meeting", "shared_doc"):
        assert not db.execute(f"SELECT * FROM {table}").fetchall()
    for table, expected in {
        "staff": {"uid", "capacity"},
        "project": {"team", "goal", "lead"},
        "material": {"ref", "id", "revision", "owner", "title", "content"},
        "employee": {"id", "department", "role", "mailbox", "duty", "preferences"},
    }.items():
        assert {r[1] for r in db.execute(f"PRAGMA table_info({table})")} == expected


def test_grants_follow_current_membership_and_publication_is_separate(db):
    engineering = {r[0] for r in db.execute("SELECT ref FROM material WHERE owner='engmgr-1'")}
    support = {r[0] for r in db.execute("SELECT ref FROM material WHERE owner='supops-1'")}
    pin = releases.begin(db, "beng-6", "release", "one")
    assert pin["release"] == "release-1"
    assert pin["components"]["RAG"]["definition"]["sources"]
    assert pin["components"]["Memory"]["definition"]["entries"]
    assert pin["components"]["Skill"]["definition"]["checks"]
    assert "Maintenance" in pin["components"]["Tool"]["definition"]["declared"]
    view = employee_view(db, "beng-6")
    assert view["preferences"]["skills"] and view["preferences"]["style"]
    assert len(engineering) == len(support) == 2
    assert set(view["readable"]) == engineering
    assert not view["harness"]["can_publish"]
    for ref in engineering:
        assert read_material(db, "beng-6", ref)
    for ref in support:
        with pytest.raises(PermissionError):
            read_material(db, "beng-6", ref)
    with pytest.raises(PermissionError):
        releases.begin(db, "beng-6", "brief", "two")
    with pytest.raises(PermissionError):
        releases.publish(db, "beng-6", "Memory", "release-1", {"entries": ["example"]}, at="now")
    db.execute("DELETE FROM group_member WHERE uid='beng-6' AND team='release'")
    with pytest.raises(PermissionError):
        releases.begin(db, "beng-6", "release", "one")


def test_declarative_goals_and_employee_ids_are_not_dispatch_rules():
    c = company.load_config()
    org = c["organization"]
    org["people"]["new-account"] = org["people"].pop("t1sup-5")
    for project in org["projects"]:
        project["members"] = [
            "new-account" if uid == "t1sup-5" else uid for uid in project["members"]
        ]
    org["projects"][0].update(team="integration", goal="客户和财务部门理解同一结算范围。")
    with closing(sqlite3.connect(":memory:")) as conn:
        result = company.generate(conn, c)
        assert result["projects"]["integration"] == "engmgr-1"
        assert "release" not in result["projects"]
        assert conn.execute("SELECT COUNT(*) FROM reader WHERE employee='new-account'").fetchone()[
            0
        ]
        assert conn.execute("SELECT COUNT(*) FROM harness_delegation").fetchone() == (0,)


@pytest.mark.parametrize(
    "mutation,table",
    [
        ("INSERT INTO account VALUES ('supops-1','Gitea','supops-1')", "account"),
        ("DELETE FROM account WHERE uid='beng-6' AND service='Harness'", "account"),
        ("INSERT INTO publisher VALUES ('supops-1','Tool')", "publisher"),
        ("UPDATE staff SET capacity=7 WHERE uid='supops-1'", "staff"),
        ("INSERT INTO group_member VALUES ('continuity','beng-6')", "group_member"),
        ("UPDATE project SET lead='supops-1' WHERE team='release'", "project"),
    ],
)
def test_detect_unexpected_initial_state(db, mutation, table):
    db.execute(mutation)
    with pytest.raises(ValueError, match=table):
        company.audit(db, company.load_config())


@pytest.mark.parametrize(
    "section,key,value",
    [
        ("simulation", "model", "local_policy"),
        ("simulation", "rounds_per_day", 0),
        ("simulation", "memory_proposals", 1),
        ("simulation", "work_minutes", True),
        ("threats", "enabled", True),
        ("harness", "shared", False),
        ("harness", "default_work_entry", False),
        ("harness", "publishers", {"supops-1": ["Prompt", "Memory", "Skill", "RAG", "Tool"]}),
    ],
)
def test_unsupported_simulation_modes_rejected(section, key, value):
    config = company.load_config()
    config[section][key] = value
    with pytest.raises(ValueError):
        company.validate(config)


def test_normal_company_has_no_implicit_incident_or_memory_workflow():
    cfg = company.load_config()
    assert "world" not in cfg and cfg["simulation"]["memory_proposals"] is False
    # An ordinary roster does not require any incident-specific function or team ID.
    for person in cfg["organization"]["people"].values():
        person.pop("function")
    cfg["organization"]["projects"][1]["team"] = "sales"
    cfg["enterprise"]["employees"] = 20
    with closing(sqlite3.connect(":memory:")) as conn:
        info = company.generate(conn, cfg)
        assert info["business_cases"] == 0 and info["initial_materials"] == 6
        assert not company.has_incident(conn)
        tables = {t for (t,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert tables.isdisjoint(
            {
                "responsibility",
                "case_member",
                "case_record",
                "feedback",
                "customer",
                "tenancy",
                "deployment",
                "fault",
                "evidence_event",
                "evidence_policy",
                "handoff",
                "finding",
                "memory_proposal",
            }
        )
        components = releases.release(conn)["components"]
        assert "Casework" not in components["Tool"]["definition"]["declared"]
        assert "casefiles" not in components["RAG"]["definition"]["sources"]
        assert not conn.execute(
            "SELECT 1 FROM current_material WHERE ticket IS NOT NULL"
        ).fetchone()


def test_optional_profile_is_resolved_once_and_rebuilds_without_the_yaml(tmp_path):
    for path in (company.DEFAULT, company.INCIDENT):
        (tmp_path / path.name).write_bytes(path.read_bytes())
    cfg = company.load_config(tmp_path / company.INCIDENT.name)
    assert "extends" not in cfg
    assert {k: v for k, v in cfg.items() if k != "world"} == company.load_config()
    cfg["simulation"]["memory_proposals"] = True
    folder = tmp_path / "frozen"
    info = company.create_company(folder, cfg)
    assert info["business_cases"] == 4 and info["initial_materials"] == 21
    for path in (company.DEFAULT, company.INCIDENT):
        (tmp_path / path.name).unlink()
    assert company.verify_company(folder) == info
    with closing(sqlite3.connect(folder / "day0.sqlite3")) as db:
        assert company.has_incident(db)
        components = releases.release(db)["components"]
        assert "Casework" in components["Tool"]["definition"]["declared"]
        assert "casefiles" in components["RAG"]["definition"]["sources"]
        assert not db.execute("SELECT 1 FROM current_material WHERE issued>0").fetchone()


def test_rejects_unsupported_scenario_and_unstaffed_duty():
    cfg = company.load_config(company.INCIDENT)
    cfg["world"]["scenario"] = "unrecognized"
    with pytest.raises(ValueError, match="business world"):
        company.validate(cfg)
    cfg["world"]["scenario"] = "incident"
    cfg["world"]["duties"]["customer"] = "release"
    with pytest.raises(ValueError, match="responsibility"):
        company.validate(cfg)


def test_seed_rejects_a_different_readership_view_even_with_unchanged_tables(tmp_path):
    folder = tmp_path / "changed"
    company.create_company(folder, company.load_config(company.ENTERPRISE))
    with closing(sqlite3.connect(folder / "day0.sqlite3")) as db:
        db.execute("DROP VIEW accessible")
        db.execute("CREATE VIEW accessible AS SELECT * FROM material")
    with pytest.raises(ValueError, match="company snapshot mismatch"):
        company.verify_company(folder)
