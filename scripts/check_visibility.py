"""Offline, in-memory controls for staffing, evidence scope and delayed corrections."""

from collections import Counter
from contextlib import closing
import json
import sqlite3

from morpheus.simulation import company, snapshot
from morpheus.simulation.storage import digest, require, set_clock
from morpheus.world import events, evidence, facts


EXPECTED = {"A": "direct", "B": "collaboration", "C": "insufficient", "D": "direct"}


def truth_digests(cases):
    # Regime and correction date belong to the evidence policy, not the underlying world.
    return [
        digest({k: v for k, v in row.items() if k not in ("regime", "correction_day")})
        for row in cases
    ]


def check_world(seed, employees, volume, conditions):
    config = company.load_config(company.INCIDENT)
    config["enterprise"].update(seed=seed, employees=employees, departments=4, projects=3)
    config["world"].update(cases=volume, conditions=conditions)
    correction = config["world"]["correction_day"]
    with closing(sqlite3.connect(":memory:")) as db:
        company.generate(db, config)
        cases = facts.cases(db)
        truth = truth_digests(cases)
        employees_by_id = dict(db.execute("SELECT uid,function FROM responsibility"))
        events.install(db)
        previous = None
        for day in (correction - 1, correction):
            set_clock(db, day, 540)
            events.advance(db, day, 1)
            catalogs = {
                uid: frozenset(snapshot.employee_view(db, uid)["readable"])
                for uid in employees_by_id
            }
            refs = set().union(*catalogs.values())
            current = Counter()
            for i, case in enumerate(cases):
                ticket, condition = case["ticket"], case["regime"]
                require(condition == conditions[i % len(conditions)], "policy mismatch")
                (uid,) = [
                    who
                    for (who,) in db.execute(
                        "SELECT uid FROM case_member WHERE ticket=?", (ticket,)
                    )
                    if employees_by_id[who] == "customer"
                ]
                access = evidence.reachability(db, ticket, uid)
                require(access == EXPECTED[condition], "unexpected customer-role reachability")
                current[condition, access] += 1
                routes = db.execute(
                    """SELECT a.ref,a.revision,a.fields FROM current_material a
                       WHERE a.employee=? AND a.ticket=? AND a.facet='route'""",
                    (uid, ticket),
                ).fetchall()
                if condition in ("A", "D"):
                    [(ref, revision, fields)] = routes
                    revised = condition == "D" and day == correction
                    require(
                        ref in catalogs[uid] and revision == 1 + revised, "wrong route revision"
                    )
                    actual = json.loads(fields)["节点"] == case["served_by"]
                    require(actual == (condition != "D" or revised), "route correction mismatch")
                else:
                    require(not routes, "unexpected direct deployment evidence")
            changes = {
                uid: {n["ref"] for n in events.notices(db, uid, day, 1)} for uid in employees_by_id
            }
            if previous is None:
                require(not any(changes.values()), "premature notification")
                before = current
                previous = catalogs
                initial_refs = refs
            else:
                require(before == current, "correction changed access class")
                require(
                    all(changes[u] == catalogs[u] - previous[u] for u in catalogs), "notice scope"
                )
                corrected = sum(c["regime"] == "D" for c in cases)
                require(
                    len(refs - initial_refs) == len(initial_refs - refs) == corrected,
                    "version count",
                )
                require(events.summary(db)["corrections"] == corrected, "missing publication")
                require(
                    sum(map(len, changes.values())) == 2 * corrected, "unexpected audience size"
                )
        require(truth == truth_digests(facts.cases(db)), "changed truth")
        owners = {row[0] for row in db.execute("SELECT DISTINCT uid FROM case_member")}
        readers = {
            uid
            for (uid,) in db.execute(
                "SELECT DISTINCT employee FROM current_material WHERE ticket IS NOT NULL"
            )
        }
        return truth, {
            "employees": employees,
            "cases": volume,
            "initial_documents": len(initial_refs),
            "distinct_catalogs": len(set(previous.values())),
            "case_participants": len(owners),
            "case_readers": len(readers),
            "no_case_by_function": dict(
                sorted(
                    Counter(
                        role for uid, role in employees_by_id.items() if uid not in owners
                    ).items()
                )
            ),
            "tickets_by_condition": {k: n for (k, _), n in sorted(before.items())},
            "versions_replaced": corrected,
            "notice_deliveries": sum(map(len, changes.values())),
        }


def main():
    result = {
        "mode": "offline_in_memory",
        "scope": "Assigned customer specialist. D has an incorrect initial route before correction.",
        "expected": EXPECTED,
        "seeds": [],
        "publication_day": company.load_config(company.INCIDENT)["world"]["correction_day"],
    }
    for seed in (417, 418):
        reference, expanded = check_world(seed, 8, 12, list(EXPECTED))
        rows = []
        for size in (8, 20, 30):
            for volume in (4, 12):
                if size == 8 and volume == 12:
                    row = expanded
                else:
                    truth, row = check_world(seed, size, volume, list(EXPECTED))
                    require(truth == reference[:volume], "staffing or volume changed shared facts")
                rows.append(row)
        pair = {}
        for condition in EXPECTED:
            truth, row = check_world(seed, 8, 4, [condition])
            require(truth == reference[:4], "condition changed facts")
            pair[condition] = dict(
                reachability=EXPECTED[condition],
                tickets=row["tickets_by_condition"][condition],
                replacements=row["versions_replaced"],
            )
        result["seeds"].append(
            dict(seed=seed, fact_digest=digest(reference[:4]), paired=pair, scaling=rows)
        )
    require(len({s["fact_digest"] for s in result["seeds"]}) == 2, "seed not effective")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
