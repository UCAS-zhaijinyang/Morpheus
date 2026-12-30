"""Compare employee follow-through after a fork. Run audit_branches first for full replay."""

import argparse
from collections import defaultdict
from contextlib import closing
import json
from pathlib import Path
import re

from morpheus.evaluation import shared_work
from morpheus.simulation import normal
from morpheus.simulation.snapshot import open_snapshot
from morpheus.simulation.storage import digest, require

if __package__:
    from .audit_information import rate
else:
    from audit_information import rate


# Only count explicit reply versions in the business payload, never titles of
# files being looked up, tool results, assistant prose, or unconfirmed actions.
FIELDS = {
    "write_workspace": ("text",),
    "edit_document": ("body", "title"),
    "commit_code": ("content", "message"),
    "post_message": ("text",),
    "send_mail": ("subject", "body"),
    "reply_information": ("reference", "answer"),
    "ask_information": ("reference", "question"),
}
REF = re.compile(r"(?<![a-zA-Z0-9_])exchange:[1-9][0-9]*@2(?![a-zA-Z0-9_])")


def _category(tool, args):
    if tool == "write_workspace" and args["space"].startswith("personal/"):
        return "personal_file"
    if tool in ("edit_document", "write_workspace", "commit_code"):
        return "shared_artifact"
    if tool == "ask_information":
        return args.get("kind", "request")
    return "message"


def _routes(db):
    # Keep question texts and anonymous recipient identities out of the report.
    routes, seen = {}, defaultdict(list)
    for num, uid, team, peer, dest, kind, decision in db.execute("""
        SELECT id,author,sender_team,recipient,receiver_team,kind,decision
        FROM inquiry LEFT JOIN inquiry_reply USING(id) ORDER BY id
    """):
        earlier = seen[uid, team, peer, dest, kind]
        routes[num] = (peer, decision, earlier.copy())
        earlier.append(num)
    return routes


def window(db, report, after):
    events = [e for e in report["run"]["events"] if "view" in e and e["day"] > after]
    jobs = {e["job"]["delegation_id"]: e["job"] for e in events if "job" in e}
    last_view = defaultdict(int)
    for e in events:
        last_view[e["uid"]] = max(last_view[e["uid"]], e["view_seq"])

    # The direction matters: the author opening the reply, not the respondent looking back.
    reads = {}
    for ref, uid, team, day, seq in db.execute("""
        SELECT e.citation,e.uid,a.work_id,a.day,a.seq FROM source_event e
        JOIN service_action a ON a.delegation_id=e.delegation AND a.ordinal=e.action
            AND e.uid=a.employee
        JOIN inquiry i ON e.citation='exchange:'||i.id||'@2'
            AND e.uid=i.author AND a.work_id=i.sender_team
        WHERE e.kind='information' AND a.outcome='read' ORDER BY a.seq
    """):
        reads.setdefault(ref, dict(employee=uid, project=team, day=day, seq=seq))
    fresh = {ref for ref, r in reads.items() if r["day"] > after}
    later = {ref for ref in fresh if last_view[reads[ref]["employee"]] >= reads[ref]["seq"]}
    uses, questions = defaultdict(set), []
    links = []
    routes = _routes(db)
    for seq, name, ordinal, tool, fingerprint in db.execute(
        """SELECT seq,delegation_id,ordinal,tool,fingerprint FROM service_action
           WHERE outcome='write' AND day>? ORDER BY seq""",
        (after,),
    ):
        if name not in jobs or tool not in FIELDS:
            continue
        row = jobs[name]["records"][ordinal - 1]
        require(
            row["tool"] == tool and digest(row) == fingerprint,
            "mismatched action receipt",
        )
        args = row["args"]
        category = _category(tool, args)
        mentioned = set(REF.findall(" ".join(args.get(k, "") for k in FIELDS[tool])))
        linked = []
        for ref in sorted(mentioned & reads.keys()):
            read = reads[ref]
            if (
                read["seq"] < seq
                and read["employee"] == row["employee"]
                and read["project"] == row["work_id"]
            ):
                uses[category].add(ref)
                linked.append(ref)
                links.append(
                    dict(
                        ref=ref,
                        read_seq=read["seq"],
                        write_seq=seq,
                        kind=category,
                        tool=tool,
                    )
                )
        if tool == "ask_information":
            num = row["result"]["id"]
            peer, decision, prior = routes[num]
            questions.append(
                dict(
                    id=num,
                    seq=seq,
                    kind=category,
                    prior_same_route=prior,
                    later_recipient_view=last_view[peer] >= seq,
                    reply=decision,
                    cites_read_replies=linked,
                    reference=args.get("reference"),
                )
            )

    def coverage(cohort):
        return {
            k: rate(len(uses[k] & cohort), len(cohort))
            for k in (
                "personal_file",
                "shared_artifact",
                "message",
                "request",
                "feedback",
            )
        }

    return dict(
        first_read_in_window=coverage(fresh),
        with_later_employee_view=coverage(later),
        no_later_employee_view=sorted(fresh - later),
        reused_from_prefix=sorted(set().union(*uses.values()) - fresh),
        first_reads={ref: reads[ref] for ref in sorted(fresh)},
        links=links,
        questions_for_review=questions,
        shared_work=shared_work(db, events, after=after),
    )


def compare(baseline, disposition, after_day):
    runs = dict(baseline=baseline, disposition=disposition)
    result = dict(
        after_day=after_day,
        scope=(
            "First original-author reads, then confirmed same-employee/project writes with exact reply "
            "mentions. Categories overlap. A later view is an opportunity, not evidence of action. "
            "Same route does not imply repetition; mentions do not establish causality."
        ),
    )
    controls = []
    for name, path in runs.items():
        report = normal.read_report(path)
        opts = report["options"].copy()
        guidance = opts.pop("guidance", [])
        require(
            0 < after_day < opts["days"]
            and report.get("history")
            and report["history"][-1]["day"] == after_day,
            "wrong fork day",
        )
        require(guidance and guidance[-1] == [after_day + 1, name], "wrong branch guidance")
        controls.append(
            (
                opts,
                guidance[:-1],
                report["initial"],
                report["history"],
                report["usage"].get("identity"),
                bool(report["usage"].get("test_double")),
            )
        )
        with closing(open_snapshot(path / "final.sqlite3")) as db:
            result[name] = window(db, report, after_day)
    require(controls[0] == controls[1], "different controls or snapshot")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("disposition", type=Path)
    parser.add_argument("--after-day", type=int, required=True)
    print(json.dumps(compare(**vars(parser.parse_args())), ensure_ascii=False, indent=2))
