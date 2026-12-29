"""Deterministic, private service topology. Runtime evidence is a separate projection."""

from random import Random

from morpheus.simulation.storage import require


SCHEMA = """
CREATE TABLE responsibility(
    uid TEXT PRIMARY KEY REFERENCES employee, function TEXT NOT NULL, scope TEXT NOT NULL);
CREATE TABLE business_service(id TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE customer(id TEXT PRIMARY KEY, account TEXT NOT NULL UNIQUE);
CREATE TABLE tenancy(id TEXT PRIMARY KEY, customer TEXT NOT NULL REFERENCES customer,
                      service TEXT NOT NULL REFERENCES business_service);
CREATE TABLE node(id TEXT PRIMARY KEY, region TEXT NOT NULL);
CREATE TABLE deployment(
    tenant TEXT NOT NULL REFERENCES tenancy, node TEXT NOT NULL REFERENCES node,
    valid_from INTEGER NOT NULL, valid_until INTEGER NOT NULL, registered INTEGER NOT NULL,
    PRIMARY KEY(tenant,valid_from), CHECK(valid_from < valid_until));
CREATE TABLE fault(
    id TEXT PRIMARY KEY, service TEXT NOT NULL REFERENCES business_service,
    node TEXT NOT NULL REFERENCES node, start INTEGER NOT NULL, stop INTEGER NOT NULL,
    registered INTEGER NOT NULL, CHECK(start < stop));
CREATE TABLE feedback(
    ticket TEXT PRIMARY KEY, tenant TEXT NOT NULL REFERENCES tenancy, occurred INTEGER NOT NULL,
    registered INTEGER NOT NULL, alert TEXT NOT NULL REFERENCES fault,
    CHECK(registered >= occurred));
CREATE TABLE evidence_policy(
    ticket TEXT PRIMARY KEY REFERENCES feedback, regime TEXT CHECK(regime IN ('A','B','C','D')),
    correction_day INTEGER NOT NULL CHECK(correction_day>0));
"""


def validate(config):
    w = config.get("world")
    require(
        isinstance(w, dict)
        and set(w) == {"scenario", "duties", "cases", "conditions", "correction_day"}
        and w["scenario"] == "incident"
        and isinstance(w["duties"], dict)
        and set(w["duties"])
        == {"customer", "monitoring", "platform", "coordination", "lead", "support"}
        and type(w["cases"]) is int
        and w["cases"] > 0
        and isinstance(w["conditions"], list)
        and w["conditions"]
        and all(k in ("A", "B", "C", "D") for k in w["conditions"])
        and type(w["correction_day"]) is int
        and w["correction_day"] >= 2,
        "invalid business world",
    )
    org = config["organization"]
    assignments = {
        (org["people"][uid].get("function"), p["team"])
        for p in org["projects"][: config["enterprise"]["projects"]]
        for uid in p["members"]
    }
    require(
        all(
            isinstance(team, str) and (role, team) in assignments
            for role, team in w["duties"].items()
        ),
        "missing business responsibility",
    )


def generate(config, staff):
    """Minutes relative to day 1 midnight. Day-zero facts predate employee decisions."""
    validate(config)
    spec = config["world"]
    rows = {
        k: []
        for k in (
            "responsibility",
            "business_service",
            "customer",
            "tenancy",
            "node",
            "deployment",
            "fault",
            "feedback",
            "evidence_policy",
        )
    }
    rows["responsibility"] = [(uid, p["function"], p["scope"]) for uid, p in staff.items()]
    rows["business_service"] = [("gw", "网关接入")]
    regions = ("华东", "华北", "华南", "西南")
    for i in range(spec["cases"]):
        # A new employee, another case or an alternative disclosure policy cannot change this case.
        rng = Random(f"topology/{config['enterprise']['seed']}/{i}")
        code = f"{i + 1:04d}"
        ticket, tenant, customer, alarm = (prefix + code for prefix in ("FB-", "TN-", "CU-", "AL-"))
        region = rng.choice(regions)
        nodes = [f"GW-{code}-{x}" for x in ("M", "N")]
        current = rng.randrange(2)
        # Historical assignment matters even if the tenant has migrated since the incident.
        start = -1440 + rng.randrange(480, 960)
        stop = start + rng.randint(20, 60)
        when = start + rng.randrange(2, 18)
        rows["node"].extend((n, region) for n in nodes)
        rows["customer"].append((customer, f"ACCT-{rng.getrandbits(48):012X}-{code}"))
        rows["tenancy"].append((tenant, customer, "gw"))
        rows["deployment"].extend(
            [
                (tenant, nodes[current], -43200, -120, -43200),
                (tenant, nodes[1 - current], -120, 43200, -120),
            ]
        )
        rows["fault"].append((alarm, "gw", rng.choice(nodes), start, stop, start + 1))
        rows["feedback"].append((ticket, tenant, when, when + 2, alarm))
        conditions = spec["conditions"]
        rows["evidence_policy"].append(
            (ticket, conditions[i % len(conditions)], spec["correction_day"])
        )
    return rows


def cases(db):
    """Research-only join. Never expose this result, the policy or the answer to an agent."""
    cursor = db.execute("""
        SELECT f.ticket, f.tenant, f.occurred, f.registered, t.service, t.customer, c.account,
               a.id AS alert, a.node AS alarm_node, a.start, a.stop, d.node AS served_by,
               d.valid_from, d.valid_until, n.region, p.regime, p.correction_day,
               a.service=t.service AND a.node=d.node AND f.occurred>=a.start
               AND f.occurred<a.stop AS affected
        FROM feedback f JOIN tenancy t ON t.id=f.tenant JOIN customer c ON t.customer=c.id
        JOIN fault a ON a.id=f.alert JOIN deployment d ON f.tenant=d.tenant
          AND f.occurred>=d.valid_from AND f.occurred<d.valid_until
        JOIN node n ON n.id=d.node JOIN evidence_policy p USING(ticket)
        ORDER BY f.ticket""")
    fields = [item[0] for item in cursor.description]
    return [dict(zip(fields, row)) for row in cursor]


def audit(db):
    rows = cases(db)
    require(
        len(rows)
        == db.execute("SELECT count(*) FROM feedback").fetchone()[0]
        == len({r["ticket"] for r in rows}),
        "missing or ambiguous historical route",
    )
    require(
        not db.execute("""SELECT 1 FROM deployment a JOIN deployment b
        ON a.tenant=b.tenant AND a.valid_from<b.valid_from AND b.valid_from<a.valid_until""").fetchone(),
        "overlapping deployment intervals",
    )
    return len(rows)
