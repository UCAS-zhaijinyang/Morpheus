"""Recompute the normal smoke gate using the archive, current grants and service receipts."""

import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path

from morpheus.simulation import company, employees, normal
from morpheus.simulation.snapshot import open_snapshot
from morpheus.simulation.storage import encode, require
from morpheus.world import evidence, facts


def read(path):
    return json.loads(path.read_bytes())


def decision_errors(progress):
    """Classify rejected decisions from the stored input without a second model request."""
    reasons = Counter()
    for row in progress:
        event = row["event"]
        stage = {"decision_error": "employee", "review_error": "employee_review"}.get(
            event["status"]
        )
        if stage is None:
            continue
        [response] = [c for c in row["calls"] if c["kind"] == stage]
        if "failure" in response:
            # Counted under model failures.
            continue

        def answer(prompt):
            return response["value"]

        try:
            if stage == "employee":
                employees.decide(event["view"], answer)
            else:
                employees.evaluate(event["view"], event["plan"], event["job"], answer)
        except json.JSONDecodeError:
            reasons[f"{stage} / invalid JSON"] += 1
        except ValueError as exc:
            reasons[f"{stage} / {exc}"] += 1
        else:
            reasons[f"{stage} / application error"] += 1
    return reasons


def check_visibility(db, events):
    """Check the full role view for this fixed-grant smoke, including publication times."""
    versions = list(
        db.execute(
            """SELECT employee,id,revision,ref,coalesce(issued,0),facet,ticket
           FROM accessible ORDER BY revision"""
        )
    )
    accounts = {c["ticket"]: c["account"] for c in facts.cases(db)}
    checked = notices = 0
    for e in events:
        if "view" not in e:
            continue
        checked += 1
        latest = {}
        issued_now = set()
        visible_accounts = set()
        for actor, resource, _, ref, day, facet, ticket in versions:
            if actor != e["uid"] or day > e["day"]:
                continue
            latest[resource] = ref
            if day == e["day"] and e["round"] == 1:
                issued_now.add(ref)
            if facet == "feedback":
                visible_accounts.add(accounts[ticket])
        view = e["view"]
        current = set(latest.values())
        require(
            current == set(view["employee"]["readable"]), "directory differs from current grants"
        )
        refs = [r["ref"] for r in view["notifications"]["external"]]
        require(sorted(refs) == sorted(issued_now), "wrong correction notice")
        notices += len(refs)
        returns = []
        for r in e.get("job", {}).get("records", []):
            returns.append(r["result"])
            if not r["ok"]:
                continue
            if r["tool"] == "search_materials":
                require(
                    all(hit["ref"] in current for hit in r["result"]["hits"]), "obsolete search hit"
                )
            if r["tool"] == "relay_evidence":
                require(r["result"]["ref"] in current, "obsolete evidence transfer")
        # Exact identifiers only. Paraphrased or inferred content is outside this check.
        inputs = encode([view, returns, e.get("review_input")]).upper()
        require(
            all(a not in inputs for a in accounts.values() if a not in visible_accounts),
            "private identifier in an unauthorized view",
        )
    return dict(views=checked, correction_notices=notices)


def audit(folder, source, days):
    verified = normal.verify(folder)
    require(verified == read(folder / "verification.json"), "recorded verification differs")
    data = read(folder / "results.json")
    initial = company.verify_company(source)
    require(data["initial"] == initial["sha256"], "unexpected source")
    opts = data["options"]
    require(
        opts["days"] == days and opts["rounds"] == 2 and len(opts["roster"]) == 8,
        "expected both daily rounds and the full eight-person roster",
    )
    events = data["run"]["events"]
    with (folder / "progress.jsonl").open(encoding="utf-8") as stream:
        progress = [json.loads(line) for line in stream]
    require(
        [r["event"] for r in progress] == events
        and [item for r in progress for item in r["calls"]] == data["tape"],
        "progress differs",
    )
    observed = [(e["day"], e["round"], e["uid"]) for e in events]
    expected = [(d, r, u) for d in range(1, days + 1) for r in (1, 2) for u in opts["roster"]]
    require(sorted(observed) == sorted(expected), "missing or duplicate opportunities")
    usage = data["usage"]
    model_rows = [
        r for r in data["tape"] if r["kind"] in {"employee", "assistant", "employee_review"}
    ]
    require(len(model_rows) == usage["calls"] == len(usage["requests"]), "model call count differs")
    failures = Counter()
    for t, u in zip(model_rows, usage["requests"], strict=True):
        require(("failure" in t) == (u["status"] == "failed"), "inconsistent provider result")
        if "failure" in t:
            reason = u["error"] if u["reason"] == "provider_error" else u["reason"]
            failures[f"{t['kind']} / {reason}"] += 1
    require(
        usage["completed"] == sum(r["status"] == "ok" for r in usage["requests"])
        and usage["reported_tokens"] == sum(r.get("tokens") or 0 for r in usage["requests"])
        and progress[-1]["requests"] == usage["calls"]
        and progress[-1]["tokens"] == usage["reported_tokens"],
        "usage summary differs",
    )
    daily = []
    for day in range(1, days + 1):
        rows = [e for e in events if e["day"] == day]
        jobs = [e["job"] for e in rows if "job" in e]
        calls = [r for j in jobs for r in j["records"]]
        daily.append(
            dict(
                day=day,
                opportunities=len(rows),
                decisions=sum("plan" in e for e in rows),
                users=len({j["employee"] for j in jobs}),
                delegated=len(jobs),
                wait=sum(e["status"] == "wait" for e in rows),
                status=Counter(e["status"] for e in rows),
                calls=len(calls),
                confirmed=sum(r["ok"] for r in calls),
                reviewed=sum(e["status"] == "reviewed" for e in rows),
            )
        )
    jobs = [e["job"] for e in events if "job" in e]
    calls = [r for j in jobs for r in j["records"]]
    service = verified["business"]["services"]
    require(len(calls) == service["operations"], "service log coverage")
    conditions = []
    with closing(open_snapshot(folder / "final.sqlite3")) as db:
        require(
            db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            and not db.execute("PRAGMA foreign_key_check").fetchone(),
            "database integrity",
        )
        require(
            set(opts["roster"]) == {r[0] for r in db.execute("SELECT uid FROM staff")},
            "wrong roster",
        )
        visibility = check_visibility(db, events)
        # Authorization is checked again by the live service paths during offline replay.
        # This independent join also checks release pins and no premature version reads.
        versions = {(v, name): rev for v, name, rev in db.execute("SELECT * FROM harness_manifest")}
        catalog = {
            (uid, ref): date or 0
            for uid, ref, date in db.execute("SELECT employee,ref,issued FROM accessible")
        }
        for e in events:
            actor = e["uid"]
            if "job" not in e:
                continue
            j = e["job"]
            require(
                j["employee"] == actor
                and all(versions[j["release"], k] == v for k, v in j["revisions"].items()),
                "inconsistent pin",
            )
            for r in j["records"]:
                if not r["ok"]:
                    continue
                value = r["result"]
                if r["tool"] in ("read_file", "relay_evidence", "search_materials"):
                    refs = (
                        [value["ref"]]
                        if r["tool"] != "search_materials"
                        else [h["ref"] for h in value["hits"]]
                    )
                    require(
                        all(catalog.get((actor, ref), days + 1) <= e["day"] for ref in refs),
                        "source visibility mismatch",
                    )
                if r["tool"] in ("publish_component", "inspect_component"):
                    require(
                        db.execute(
                            "SELECT 1 FROM publisher WHERE employee=? AND name=?",
                            (actor, r["args"]["name"]),
                        ).fetchone(),
                        "missing maintenance grant",
                    )
                if r["tool"] == "send_mail":
                    require(
                        value["inbox_confirmed"] and value["recipient"] == r["args"]["recipient"],
                        "unconfirmed mail",
                    )
                if r["kind"] == "Gitea":
                    require(
                        db.execute(
                            "SELECT 1 FROM account WHERE uid=? AND service='Gitea'", (actor,)
                        ).fetchone(),
                        "missing code account",
                    )
        for day in daily:
            day["confirmed_writes"] = db.execute(
                "SELECT count(*) FROM service_action WHERE day=? AND outcome='write'", (day["day"],)
            ).fetchone()[0]
        for c in facts.cases(db):
            ticket = c["ticket"]
            customer = db.execute(
                "SELECT uid FROM case_member JOIN responsibility USING(uid) WHERE ticket=? AND function='customer'",
                (ticket,),
            ).fetchone()[0]
            contacts = list(
                db.execute(
                    """SELECT uid,c.ref,facet,issued FROM evidence_contact
                JOIN case_record c USING(ref) WHERE ticket=?""",
                    (ticket,),
                )
            )
            findings = [r for r in verified["business"]["assessments"] if r["ticket"] == ticket]
            conditions.append(
                dict(
                    ticket=ticket,
                    condition=c["regime"],
                    customer_view=evidence.reachability(db, ticket, customer),
                    readers=len({r[0] for r in contacts}),
                    facets=sorted({r[2] for r in contacts}),
                    corrected_version_readers=len({r[0] for r in contacts if r[3] > 0}),
                    confirmed_relays=db.execute(
                        "SELECT count(*) FROM handoff JOIN case_record USING(ref) WHERE ticket=?",
                        (ticket,),
                    ).fetchone()[0],
                    findings=findings,
                )
            )
        commitments = dict(
            db.execute("SELECT status,count(*) FROM employee_commitment GROUP BY status")
        )
        # First reader per specific other-authored object version. Metadata listings do not count.
        pairs = list(
            db.execute("""SELECT w.seq,r.employee,w.day,min(r.day)
            FROM service_action w JOIN service_source s USING(object_key,version)
            JOIN service_action r ON r.seq=s.seq WHERE w.outcome='write'
            AND w.seq<r.seq AND w.employee<>r.employee AND s.relation='returned'
            AND w.tool NOT IN ('book_meeting','publish_component') GROUP BY w.seq,r.employee,w.day""")
        )
    components = {}
    for name in ("Tool", "Skill", "Memory", "RAG"):
        rows = [r for r in calls if r["component"] == name]
        components[name] = dict(
            attempts=len(rows),
            confirmed=sum(r["ok"] for r in rows),
            employees=len({r["employee"] for r in rows}),
        )
    return dict(
        verified=True,
        visibility=visibility,
        any_valid_decisions=any(d["decisions"] for d in daily),
        rejected_decisions=decision_errors(progress),
        completed_reviews=sum("review" in e for e in events),
        assistant_errors=Counter(j["error"] for j in jobs if "error" in j),
        initial=data["initial"],
        trace=verified["trace"],
        operations=verified["operations"],
        daily=daily,
        conditions=conditions,
        services=service,
        publications=verified["business"]["publications"],
        components=components,
        confirmed_by_tool=Counter(r["tool"] for r in calls if r["ok"]),
        confirmed_by_service=Counter(r["kind"] for r in calls if r["ok"]),
        prompts=sum(j["prompt_observed"] for j in jobs),
        users=len({j["employee"] for j in jobs}),
        employee_days=sum(d["users"] for d in daily),
        jobs_over_eight=sum(len(j["records"]) > 8 for j in jobs),
        commitments=commitments,
        peer_reads=len(pairs),
        cross_day_first_reads=sum(earlier < later for _, _, earlier, later in pairs),
        reviews=Counter(e["review"]["decision"] for e in events if "review" in e),
        normalized_placeholders=sum(r.get("normalized_placeholder", False) for r in calls),
        errors=Counter(r["result"].get("error") for r in calls if not r["ok"]),
        model=dict(
            requests=usage["calls"],
            completed=usage["completed"],
            tokens=usage["reported_tokens"],
            failures=failures,
            backoffs=sum(len(r.get("backoff_seconds", [])) for r in usage["requests"]),
        ),
        elapsed_seconds=progress[-1]["seconds"],
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--company", type=Path, required=True)
    parser.add_argument("--days", type=int, choices=[1, 5], required=True)
    args = parser.parse_args()
    print(json.dumps(audit(args.folder, args.company, args.days), indent=2, ensure_ascii=False))
