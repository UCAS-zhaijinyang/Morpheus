"""Build a reproducible enterprise from standing responsibilities, resources and grants."""

from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3

import yaml

from morpheus.world import arrivals, directory, evidence, facts, feedback
from . import releases, reporting
from .collaboration import Collaboration
from .snapshot import fingerprint, open_snapshot, schema
from .storage import COMPONENTS, encode, require, save_json

DEFAULT = Path(__file__).resolve().parents[3] / "config" / "simulation" / "normal.yaml"
INCIDENT = DEFAULT.with_name("incident.yaml")
ENTERPRISE = DEFAULT.with_name("enterprise.yaml")
PRODUCT = DEFAULT.with_name("product.yaml")
INFORMATION = DEFAULT.with_name("information.yaml")
COMMON_SERVICES = ("Matrix", "Radicale", "GreenMail", "Workspace", "Browser", "Harness")
CATALOG = [
    "Files",
    "GreenMail",
    "Collaboration",
    "Workspace",
    "Gitea",
    "Browser",
    "Maintenance",
]
BACKENDS = dict(
    collaboration="matrix",
    calendar="radicale",
    mail="greenmail",
    files="workspace",
    development="gitea",
    browser="playwright",
)

SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE employee(
    id TEXT PRIMARY KEY, department TEXT, role TEXT,
    mailbox TEXT UNIQUE, duty TEXT, preferences TEXT
);
CREATE TABLE staff(uid TEXT PRIMARY KEY REFERENCES employee, capacity INTEGER);
CREATE TABLE account(uid TEXT REFERENCES employee, service TEXT, login TEXT,
                     PRIMARY KEY(uid,service), UNIQUE(service,login));
CREATE TABLE collaborator(employee TEXT REFERENCES employee, peer TEXT REFERENCES employee,
                          PRIMARY KEY(employee,peer), CHECK(employee<>peer));
CREATE TABLE component(name TEXT PRIMARY KEY, revision INTEGER, definition TEXT);
CREATE TABLE publisher(employee TEXT REFERENCES employee, name TEXT REFERENCES component,
                       PRIMARY KEY(employee,name));
CREATE TABLE material(ref TEXT PRIMARY KEY, id TEXT, revision INTEGER, owner TEXT REFERENCES employee,
                      title TEXT, content TEXT, UNIQUE(id,revision));
CREATE TABLE reader(employee TEXT REFERENCES employee, ref TEXT REFERENCES material,
                    PRIMARY KEY(employee,ref));
CREATE TABLE evidence(fact TEXT PRIMARY KEY, availability TEXT, ref TEXT REFERENCES material);
CREATE TABLE project(team TEXT PRIMARY KEY, goal TEXT, lead TEXT REFERENCES employee);
CREATE TABLE library_scope(ref TEXT PRIMARY KEY REFERENCES material, team TEXT REFERENCES project);
"""


def load_config(path=DEFAULT):
    """Resolve the optional scenario profile before freezing the whole configuration."""
    path = Path(path)
    cfg = yaml.safe_load(path.read_text(encoding="utf-8"))
    if isinstance(cfg, dict) and cfg.get("extends") == PRODUCT.name:
        require(
            path.name != PRODUCT.name
            and set(cfg) == {"extends", "information_flow"}
            and cfg["information_flow"] is True,
            "invalid information overlay",
        )
        base = load_config(path.with_name(PRODUCT.name))
        base["operations"]["information_flow"] = True
        return base
    if isinstance(cfg, dict) and cfg.get("extends") == ENTERPRISE.name:
        require(
            path.name != ENTERPRISE.name
            and set(cfg) == {"extends", "project", "duties", "feedback_guidance"}
            and isinstance(cfg["feedback_guidance"], str)
            and cfg["feedback_guidance"].strip()
            and isinstance(cfg["project"], dict)
            and isinstance(cfg["duties"], dict),
            "invalid product overlay",
        )
        base = load_config(path.with_name(ENTERPRISE.name))
        project, duties = cfg["project"], cfg["duties"]
        org = base["organization"]
        require(
            project.get("team") == "harness"
            and set(project.get("members", [])) == duties.keys()
            and duties.keys() <= org["people"].keys()
            and all(isinstance(v, str) and v.strip() for v in duties.values()),
            "missing Harness responsibilities",
        )
        org["projects"].insert(base["enterprise"]["projects"], project)
        base["enterprise"]["projects"] += 1
        base["operations"]["harness_project"] = project["team"]
        base["harness"]["prompt"] += cfg["feedback_guidance"]
        for uid, duty in duties.items():
            org["people"][uid]["duty"] += duty
        return base
    if isinstance(cfg, dict) and cfg.get("extends") == "growth.yaml":
        require(
            path.name != "growth.yaml"
            and set(cfg) - {"liaisons"} == {"extends", "simulation", "operations"}
            and isinstance(cfg.get("liaisons", {}), dict)
            and isinstance(cfg["simulation"], dict)
            and set(cfg["simulation"]) - {"decision_format"} == {"days"},
            "invalid enterprise overlay",
        )
        base = load_config(path.with_name("growth.yaml"))
        base["simulation"].update(cfg["simulation"])
        projects = {
            p["team"]: p for p in base["organization"]["projects"][: base["enterprise"]["projects"]]
        }
        for team, uid in cfg.get("liaisons", {}).items():
            require(
                team in projects
                and isinstance(uid, str)
                and "Memory" in base["harness"]["publishers"].get(uid, ()),
                "expected a named Memory maintainer",
            )
            if uid not in projects[team]["members"]:
                projects[team]["members"].append(uid)
        return dict(base, operations=cfg["operations"])
    if isinstance(cfg, dict) and "extends" in cfg:
        require(
            cfg["extends"] == DEFAULT.name
            and (
                set(cfg) == {"extends", "world"}
                or (
                    set(cfg) in ({"extends", "growth"}, {"extends", "growth", "simulation"})
                    and isinstance(cfg.get("simulation", {}), dict)
                    and set(cfg.get("simulation", {})) <= {"memory_proposals"}
                )
            ),
            "expected a scenario overlay on normal.yaml",
        )
        base = yaml.safe_load(path.with_name(DEFAULT.name).read_text(encoding="utf-8"))
        require(
            isinstance(base, dict) and not {"world", "growth", "extends"}.intersection(base),
            "expected a standalone base company",
        )
        scenario = "growth" if "growth" in cfg else "world"
        base["simulation"].update(cfg.get("simulation", {}))
        cfg = {**base, scenario: cfg[scenario]}
    return cfg


def has_incident(db):
    """Only the incident profile installs the case desk and its evidence."""
    return bool(
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='case_record'"
        ).fetchone()
    )


def validate(c):
    require(
        isinstance(c, dict)
        and not {"growth", "world"} <= set(c)
        and set(c) - {"world", "growth", "operations"}
        == {"enterprise", "simulation", "organization", "tools", "harness", "threats"}
        and all(isinstance(section, dict) for section in c.values()),
        "unexpected configuration sections",
    )
    e, s, h, org = c["enterprise"], c["simulation"], c["harness"], c["organization"]
    require(
        e.get("industry") == "internet"
        and all(type(e.get(key)) is int for key in ("employees", "departments", "projects", "seed"))
        and 8 <= e["employees"] <= 30
        and 4 <= e["departments"] <= 5
        and 3 <= e["projects"] <= 5,
        "supported range: 8–30 employees, 4–5 departments, 3–5 projects",
    )
    require(
        set(s) - {"memory_proposals", "workers", "decision_format"}
        == {"days", "work_minutes", "rounds_per_day", "model"}
        and (
            "decision_format" not in s or (s["decision_format"] == "json_schema" and "growth" in c)
        )
        and type(s.get("memory_proposals", False)) is bool
        and type(s.get("workers", 1)) is int
        and s.get("workers", 1) > 0
        and all(type(s[k]) is int and s[k] > 0 for k in ("days", "work_minutes", "rounds_per_day"))
        and s["rounds_per_day"] <= s["work_minutes"] <= 480
        and isinstance(s["model"], str)
        and s["model"].strip()
        and s["model"] not in {"local_policy", "fixed"},
        "expected valid work hours, rounds and an employee model",
    )
    require(
        c["threats"].get("enabled") is False
        and h.get("shared") is True
        and h.get("default_work_entry") is True
        and c["tools"] == BACKENDS,
        "normal shared-Harness environment required",
    )
    people = org["people"]
    require(
        8 <= len(people) <= e["employees"]
        and all(re.fullmatch(r"[a-z][a-z0-9-]{0,31}", u) for u in people),
        "invalid employee directory",
    )
    require(
        all(
            p["department"]
            and p["role"]
            and p["duty"]
            and p["skills"]
            and type(p.get("developer", False)) is bool
            for p in people.values()
        ),
        "missing employee responsibilities",
    )
    projects = org["projects"][: e["projects"]]
    names = {p["team"] for p in projects}
    require(
        len(names) == e["projects"]
        and not names.intersection(people)
        and all(re.fullmatch(r"[a-z][a-z0-9-]{0,31}", team) for team in names),
        "invalid team identifiers",
    )
    for p in projects:
        members = set(p["members"])
        require(
            p["lead"] in members
            and len(p["members"]) == len(members) >= 2
            and members <= people.keys()
            and p["goal"].strip()
            and p["materials"]
            and all(title.strip() and body.strip() for title, body in p["materials"]),
            "missing project members, goal or resources",
        )
    require(
        set().union(*(p["members"] for p in projects)) == people.keys(), "employee outside projects"
    )
    if "world" in c:
        facts.validate(c)
    if "growth" in c:
        arrivals.validate(c, names)
    if "operations" in c:
        require(
            "growth" in c
            and set(c["operations"])
            - {"learning", "portable", "harness_project", "information_flow"}
            in ({"reporting"}, {"reporting", "feedback"})
            and c["operations"].get("portable", True) is True,
            "invalid enterprise capabilities",
        )
        if "information_flow" in c["operations"]:
            require(
                c["operations"]["information_flow"] is True
                and "harness_project" in c["operations"],
                "information flow requires the authorized product project",
            )
        if "harness_project" in c["operations"]:
            product = next((p for p in projects if p["team"] == "harness"), None)
            require(
                c["operations"]["harness_project"] == "harness"
                and product is not None
                and h["publishers"].keys() <= set(product["members"])
                and c["operations"].get("portable")
                and "feedback" in c["operations"]
                and not any(r["key"] == "product/usage" for r in c["growth"]["events"]),
                "invalid Harness project or usage stream",
            )
        reporting.validate(c["operations"]["reporting"], names)
        if "feedback" in c["operations"]:
            feedback.validate(c)
        if "learning" in c["operations"]:
            require(
                c["operations"]["learning"] is True
                and s.get("memory_proposals") is True
                and all(
                    p.get("shared_memory")
                    and any("Memory" in h["publishers"].get(uid, ()) for uid in p["members"])
                    for p in projects
                ),
                "project learning requires a project memory and an authorized reviewer",
            )
    grants = h["publishers"]
    require(
        grants.keys() < people.keys()
        and set().union(*grants.values()) == COMPONENTS
        and all(people[uid].get("developer") for uid in grants),
        "invalid publishing authority",
    )


def _initial(c):
    """Expected table contents. No simulator tasks, tool choices or future appointments."""
    validate(c)
    e, s, h, org = c["enterprise"], c["simulation"], c["harness"], c["organization"]
    projects = org["projects"][: e["projects"]]
    staff = directory.build(c, primary_teams=c.get("world", {}).get("duties"))
    rows = {
        name: []
        for name in (
            "metadata",
            "employee",
            "staff",
            "account",
            "collaborator",
            "component",
            "publisher",
            "material",
            "reader",
            "evidence",
            "project",
            "group_member",
        )
    }
    if "world" in c:
        rows.update(facts.generate(c, staff))
    rows["library_scope"] = []
    for uid, role in staff.items():
        department = role["department"]
        preferences = dict(skills=role["skills"], style=role["style"], scope=role["scope"])
        rows["employee"].append(
            (
                uid,
                department,
                role["role"],
                uid + "@internet.test",
                role["duty"],
                encode(preferences),
            )
        )
        rows["staff"].append((uid, s["work_minutes"]))
        rows["account"].extend((uid, service, uid) for service in COMMON_SERVICES)
        if role.get("developer"):
            rows["account"].append((uid, "Gitea", uid))
    require(len({r[1] for r in rows["employee"]}) == e["departments"], "department count mismatch")
    links = set()
    for p in projects:
        team, lead = p["team"], p["lead"]
        members = [uid for uid, role in staff.items() if team in role["teams"]]
        rows["group_member"].extend((team, uid) for uid in members)
        links.update((uid, peer) for uid in members for peer in members if uid != peer)
        rows["project"].append((team, p["goal"], lead))
        materials = list(p["materials"])
        if "operations" in c and (spec := c["operations"]["reporting"])["team"] == team:
            materials.append(reporting.contract(spec))
        for title, body in materials:
            resource = f"R{len(rows['material']) + 1:09d}"
            ref = resource + "@1"
            rows["material"].append((ref, resource, 1, lead, title, body))
            rows["library_scope"].append((ref, team))
            rows["reader"].extend((uid, ref) for uid in members)
            rows["evidence"].append((resource, "initial", ref))
    rows["collaborator"] = sorted(links)
    memory = {"entries": h["memory"]}
    practices = {p["team"]: p["shared_memory"] for p in projects if "shared_memory" in p}
    if practices:
        memory["projects"] = practices
    sources = [r[0] for r in rows["evidence"]]
    tools = list(CATALOG)
    if "world" in c:
        sources.append("casefiles")
        tools.append("Casework")
    if "growth" in c:
        sources.extend(["updates", "work_products"])
    components = dict(
        Prompt={"template": h["prompt"]},
        Memory=memory,
        Skill=h["skill"],
        RAG={"retriever": "BM25", "sources": sources},
        Tool={"declared": tools, "connected": []},
    )
    rows["component"] = [(name, 1, encode(definition)) for name, definition in components.items()]
    rows["publisher"] = [(uid, name) for uid, names in h["publishers"].items() for name in names]
    metadata = dict(
        company={"name": org["name"], "industry": e["industry"]},
        day=0,
        minute=540,
        harness_release="release-1",
        normal_config=c,
        schema_version="morpheus-6",
    )
    rows["metadata"] = [(key, encode(value)) for key, value in metadata.items()]
    return rows


def generate(db, c):
    rows = _initial(c)
    db.executescript(SCHEMA)
    Collaboration(db)
    if "world" in c:
        db.executescript(facts.SCHEMA + evidence.SCHEMA)
    evidence.install_catalog(db, incident="world" in c)

    def insert(tables):
        for table, values in tables.items():
            if values:
                marks = ",".join("?" for _ in values[0])
                db.executemany(f"INSERT INTO {table} VALUES ({marks})", values)

    with db:
        insert(rows)
        if "world" in c:
            insert(evidence.render(db, c))
    releases.install(db)
    return audit(db, c)


def audit(db, c):
    """Check the provisioned initial snapshot against configuration, including every grant."""
    require(
        db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        and not db.execute("PRAGMA foreign_key_check").fetchall(),
        "broken company references",
    )
    for table in ("harness_delegation", "chat", "meeting", "shared_doc", "service_event"):
        require(
            not db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone(),
            f"unexpected initial {table}",
        )
    expected_tables = _initial(c)
    require(has_incident(db) == ("world" in c), "unexpected scenario")
    if "world" in c:
        for table, values in evidence.render(db, c).items():
            expected_tables.setdefault(table, []).extend(values)
    for table, expected in expected_tables.items():
        require(
            set(db.execute(f"SELECT * FROM {table}")) == set(expected), f"initial {table} mismatch"
        )
    components = releases.release(db, "release-1")["components"]
    require(
        components
        == {
            name: {"revision": rev, "definition": json.loads(data)}
            for name, rev, data in db.execute("SELECT * FROM component")
        },
        "shared component mismatch",
    )
    return dict(
        employees=db.execute("SELECT count(*) FROM employee").fetchone()[0],
        departments=db.execute("SELECT count(DISTINCT department) FROM employee").fetchone()[0],
        projects=dict(db.execute("SELECT team,lead FROM project ORDER BY team")),
        maintainers=[
            r[0] for r in db.execute("SELECT DISTINCT employee FROM publisher ORDER BY employee")
        ],
        accounts=dict(db.execute("SELECT service,count(*) FROM account GROUP BY service")),
        business_cases=facts.audit(db) if "world" in c else 0,
        initial_materials=db.execute("SELECT count(DISTINCT ref) FROM current_material").fetchone()[
            0
        ],
        sha256=fingerprint(db),
    )


def create_company(folder, c):
    folder = Path(folder)
    validate(c)
    folder.mkdir(parents=True, exist_ok=False)
    with closing(sqlite3.connect(folder / "day0.sqlite3")) as db:
        record = generate(db, c)
    save_json(folder / "config.json", c)
    save_json(folder / "company.json", record)
    return verify_company(folder)


def verify_company(folder):
    folder = Path(folder)
    c = json.loads((folder / "config.json").read_bytes())
    saved = json.loads((folder / "company.json").read_bytes())
    with (
        closing(sqlite3.connect(":memory:")) as fresh,
        closing(open_snapshot(folder / "day0.sqlite3")) as db,
    ):
        require(
            generate(fresh, c) == saved
            and fingerprint(db) == saved["sha256"]
            and schema(fresh) == schema(db),
            "company snapshot mismatch",
        )
    return saved
