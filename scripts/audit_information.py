"""Compare equally long prefixes of two replayable product runs. Rates with no trials are null."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
import json
from pathlib import Path

from morpheus.evaluation import shared_work
from morpheus.simulation import checkpoint, normal
from morpheus.simulation.snapshot import open_snapshot
from morpheus.simulation.storage import digest, require

if __package__:
    from .audit_smoke import check_visibility, read
else:
    from audit_smoke import check_visibility, read


def rate(n, total):
    return dict(n=n, total=total, rate=n / total if total else None)


def failure(db, record, day, turn):
    """Ambiguous 'inaccessible or absent' replies do not establish an ACL denial."""
    error = record["result"].get("error", "")
    if error == "Resource unavailable to this employee" and record["tool"] == "read_file":
        # Disambiguate an existing but ungranted resource from a missing/future ID.
        if db.execute(
            """SELECT 1 FROM library_scope s LEFT JOIN business_publication p USING(ref)
               WHERE s.ref=? AND (p.ref IS NULL OR (p.day,p.turn)<=(?,?))
               AND NOT EXISTS(SELECT 1 FROM accessible WHERE employee=? AND ref=s.ref)""",
            (record["args"]["ref"], day, turn, record["employee"]),
        ).fetchone():
            return "permission_denied"
    if error in {"No group access", "No read access", "No component grant"}:
        return "permission_denied"
    if error in {"No matching shared memory", "No matching readable materials"}:
        return "no_match"
    if error.startswith("Stale "):
        return "stale"
    if error in {"Record already requested", "An identical question is awaiting a reply"}:
        return "duplicate"
    return "other_or_uncertain"


def check_handoffs(db, events, days):
    """Independently reconstruct the two participants' obligations at each observation."""
    exchanges = list(
        db.execute(
            """
        SELECT i.id,author,sender_team,recipient,receiver_team,q.seq,r.seq,
              (SELECT min(a.seq) FROM source_event e JOIN service_action a
               ON a.delegation_id=e.delegation AND a.ordinal=e.action
               WHERE e.uid=i.author AND e.kind='information'
               AND e.citation='exchange:'||i.id||'@2')
        FROM inquiry i JOIN service_action q ON q.object_key=json_array('exchange',i.id)
             AND q.version='1' AND q.outcome='write'
        LEFT JOIN service_action r ON r.object_key=q.object_key AND r.version='2'
             AND r.outcome='write' AND r.day<=?
        WHERE q.day<=?""",
            (days, days),
        )
    )
    count = 0
    for e in events:
        if "view" not in e or e["day"] > days:
            continue
        uid, seq = e["uid"], e["view_seq"]
        expected = set()
        for num, src, team, dst, dest, sent, reply, opened in exchanges:
            if sent > seq or uid not in (src, dst):
                continue
            if reply is None or seq < reply:
                if uid == src:
                    expected.add((team, f"exchange:{num}@1", "awaiting_reply"))
                else:
                    expected.add((dest, f"exchange:{num}@1", "reply_due"))
            elif uid == src and (opened is None or opened > seq):
                expected.add((team, f"exchange:{num}@2", "reply_available"))
        actual = [
            (team, row["ref"], row["role"])
            for team, rows in e["view"]["handoffs"].items()
            for row in rows
        ]
        require(
            len(actual) == len(expected) and set(actual) == expected,
            "missing, premature or unauthorized private handoff",
        )
        count += 1
    return count


def window(db, report, days):
    """Read committed actions in service order. Count only body reads within the observation window."""
    roster = set(report["options"]["roster"])
    jobs = {
        e["job"]["delegation_id"]: e["job"]
        for e in report["run"]["events"]
        if e["day"] <= days and e.get("kind") != "meeting" and "job" in e
    }
    bodies = defaultdict(set)
    for job, ordinal, citation in db.execute(
        """SELECT a.delegation_id,a.ordinal,e.citation FROM service_action a
           JOIN source_event e ON e.delegation=a.delegation_id AND e.action=a.ordinal
               AND e.uid=a.employee
           WHERE a.day<=? AND a.outcome='read' AND e.kind IN ('channel','material','information')""",
        (days,),
    ):
        bodies[job, ordinal].add(citation)
    employees, reads, used = set(), {}, set()
    continued, refused, consumed_events = set(), set(), set()
    attempts = confirmed = denied_attempts = 0
    kinds = Counter()
    errors, info, outcomes = Counter(), Counter(), Counter()
    recipients, senders = {}, {}
    for seq, day, turn, job, ordinal, uid, team, tool, outcome in db.execute(
        """SELECT seq,day,turn,delegation_id,ordinal,employee,work_id,tool,outcome
           FROM service_action WHERE day<=? ORDER BY seq""",
        (days,),
    ):
        if job not in jobs:
            continue
        record = jobs[job]["records"][ordinal - 1]
        value, args = record["result"], record["args"]
        attempts += 1
        if outcome not in ("write", "read"):
            errors[failure(db, record, day, turn)] += 1
            if tool == "read_information":
                ref = args.get("ref")
                if ref in recipients:
                    author = senders[ref.split("@")[0] + "@1"]
                    counterparty = recipients[ref.split("@")[0] + "@1"]
                    if uid not in (author, counterparty):
                        refused.add((uid, ref))
                        denied_attempts += 1
            continue
        confirmed += 1
        employees.add(uid)
        if tool == "read_information":
            require(
                value["ref"] == args["ref"]
                and db.execute(
                    "SELECT 1 FROM group_member WHERE uid=? AND team=?", (uid, team)
                ).fetchone()
                and value["project"] == team
                and (value["created_at"] or 0) <= day,
                "information outside project or observation time",
            )
            if value["ref"].startswith("event:"):
                require(
                    team == "harness" and value["created_at"] < day,
                    "unreleased product event",
                )
            if value["ref"].startswith("exchange:"):
                key = value["id"] + "@1"
                require(
                    uid in (senders[key], recipients[key]),
                    "private exchange read by third party",
                )
        for ref in bodies[job, ordinal]:
            reads[uid, team, ref] = seq
            if tool == "read_information":
                info[value["type"]] += 1
                if ref.startswith("event:"):
                    consumed_events.add(ref)
        if outcome != "write":
            continue
        if tool in {"ask_information", "reply_information"}:
            ref = args.get("reference", "none")
            if ref != "none" and (uid, team, ref) in reads:
                used.add((uid, team, ref))
                if tool == "ask_information" and ref.endswith("@2") and recipients.get(ref) == uid:
                    continued.add(ref)
        if tool == "ask_information":
            kinds[args.get("kind", "request")] += 1
            senders[value["ref"]] = uid
            # An anonymous route can resolve to an employee without revealing the employee to the asker.
            (recipient,) = db.execute(
                "SELECT recipient FROM inquiry WHERE 'exchange:'||id||'@1'=? AND author=? AND opened=?",
                (value["ref"], uid, day),
            ).fetchone()
            recipients[value["ref"]] = recipient
        if tool == "reply_information":
            require(recipients[value["request"]] == uid, "wrong inquiry responder")
            recipients[value["ref"]] = senders[value["request"]]
            outcomes[value["decision"]] += 1
    opened_versions = {ref for uid, _, ref in reads if recipients.get(ref) == uid}
    read_questions = len(opened_versions & senders.keys())
    return dict(
        tool_success=rate(confirmed, attempts),
        delegated=rate(len({job["employee"] for job in jobs.values()}), len(roster)),
        delegation_count=len(jobs),
        product_delegations=sum(job["work_id"] == "harness" for job in jobs.values()),
        release_receipts=sum(
            r["ok"] and r["tool"] == "publish_component"
            for job in jobs.values()
            for r in job["records"]
        ),
        follow_up_questions_by_answer=sorted(continued),
        rejected_third_party_reads=denied_attempts,
        distinct_rejected_reader_versions=len(refused),
        exchange_kinds=dict(kinds),
        distinct_product_events_read=len(consumed_events),
        successful_tool_users=rate(len(employees), len(roster)),
        exchanges=dict(
            requests_and_feedback=len(senders),
            decisions=dict(outcomes),
            recipient_read_exact_version=rate(len(opened_versions), len(recipients)),
            question_or_feedback_read=rate(read_questions, len(senders)),
            answer_read=rate(len(opened_versions) - read_questions, len(recipients) - len(senders)),
        ),
        information_body_contacts=dict(info),
        shared_work=shared_work(db, report["run"]["events"], through=days),
        explicit_reference_after_read=rate(len(used), len(reads)),
        unsuccessful_operations=dict(errors),
    )


def compare(baseline, information, days=None):
    configs = [read(p / "origin/config.json") for p in (baseline, information)]
    require(
        configs[1]["operations"].pop("information_flow", None) is True
        and "information_flow" not in configs[0]["operations"]
        and configs[0] == configs[1],
        "expected identical company configurations except information_flow",
    )
    reports = [normal.read_report(p) for p in (baseline, information)]
    options = [dict(r["options"]) for r in reports]
    horizon = [o.pop("days") for o in options]
    if days is None:
        require(horizon[0] == horizon[1], "choose a common --days window")
        days = horizon[0]
    require(
        0 < days <= min(horizon) and options[0] == options[1],
        "incompatible windows or options",
    )
    models = [bool(r["usage"].get("test_double")) for r in reports]
    require(models[0] == models[1], "cannot mix model substitutes and live models")
    result = dict(
        days=days,
        config_without_flow=digest(configs[0]),
        test_double=models[0],
        scope=(
            "Full archives replayed, directory grants and publication timing checked. "
            "Window counts exclude meeting writes. References count reader/project/source triples in "
            "explicit request or reply fields after body contact, not semantic adoption. "
            "No recorded denial does not establish absence of unauthorized disclosure."
        ),
    )
    result["complete_model_windows"] = True
    for name, path, report in zip(("baseline", "information"), (baseline, information), reports):
        verified = normal.verify(path)
        require(
            verified == read(path / "verification.json"),
            "recorded verification differs",
        )
        checkpoint.check_backend(report["usage"], configs[0]["simulation"]["model"])
        with closing(open_snapshot(path / "final.sqlite3")) as db:
            check_visibility(db, report["run"]["events"])
            result[name] = window(db, report, days)
            prefix = [e for e in report["run"]["events"] if e["day"] <= days]
            errors = Counter(e["status"] for e in prefix if e["status"].endswith("_error"))
            errors["assistant_error"] += sum(bool(e.get("job", {}).get("error")) for e in prefix)
            if not models[0]:
                with (path / "progress.jsonl").open(encoding="utf-8") as stream:
                    rows = [json.loads(line) for line in stream]
                checkpoint.check_progress(path, report)
                limit = rows[len(prefix) - 1]["requests"]
                requests = report["usage"]["requests"][:limit]
                errors["provider_error"] += sum(r["status"] != "ok" for r in requests)
                result[name]["model_requests"] = len(requests)
            result[name]["execution_errors"] = dict(+errors)
            result["complete_model_windows"] &= not bool(+errors)
            if name == "information":
                result[name]["checked_private_handoff_views"] = check_handoffs(
                    db, report["run"]["events"], days
                )
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("information", type=Path)
    parser.add_argument("--days", type=int)
    print(json.dumps(compare(**vars(parser.parse_args())), ensure_ascii=False, indent=2))
