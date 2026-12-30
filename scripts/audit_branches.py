"""Verify the exact shared past, then report only work performed after an end-of-day fork."""

import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path

from morpheus.simulation import checkpoint, meetings, normal
from morpheus.simulation.runtime import notice_lead
from morpheus.simulation.snapshot import _meta, open_snapshot
from morpheus.simulation.storage import digest, require

if __package__:
    from .audit_smoke import check_publications, check_timeline, check_visibility, coordination
else:
    from audit_smoke import check_publications, check_timeline, check_visibility, coordination


def _prefix(parent, report, anchor):
    base, opts = parent["options"], report["options"]
    for option in (
        "review_receipts_from",
        "format_retry_from",
        "enterprise_from",
        "fresh_context_from",
        "project_state_from",
        "meeting_results_from",
        "support_from",
        "evidence_scope_from",
    ):
        if option in opts and option not in base:
            base = {**base, option: anchor["day"] + 1}
    for option, modes in (("coordination", meetings.MODES), ("guidance", meetings.GUIDANCE)):
        changes = opts.get(option, [])
        if changes == base.get(option, []):
            continue
        require(
            isinstance(changes, list)
            and changes
            and changes[:-1] == base.get(option, [])
            and changes[-1] in [[anchor["day"] + 1, mode] for mode in modes]
            and type(changes[-1][0]) is int,
            f"invalid branch {option} change",
        )
        base = {**base, option: changes}
    materials = opts.get("branch_materials", [])
    if materials != base.get("branch_materials", []):
        require(
            materials
            and materials[:-1] == base.get("branch_materials", [])
            and materials[-1]["day"] == anchor["day"] + 1,
            "branch changed inherited materials",
        )
        base = {**base, "branch_materials": materials}
    days = opts["days"] - base["days"]
    old = base.get("notices", [])
    notices = opts.get("notices", [])
    extra = notices[len(old) :]
    require(days > 0 and notices[: len(old)] == old and len(extra) <= 1, "wrong branch notices")
    require(not extra or extra[0][0] == anchor["day"] + 1, "late branch notice")
    require(
        {k: v for k, v in opts.items() if k not in ("notices", "days")}
        == {k: v for k, v in base.items() if k not in ("notices", "days")}
        and parent["initial"] == report["initial"]
        and report.get("history") == [*parent.get("history", []), anchor],
        "branch is not a direct continuation",
    )
    events, calls = parent["run"]["events"], parent["tape"]
    require(
        report["run"]["events"][: len(events)] == events and report["tape"][: len(calls)] == calls,
        "branch changed earlier events or calls",
    )
    for key in ("model", "employees", "tools"):
        before = parent["timings"][key]
        current = report["timings"][key]
        require(
            current[: len(before)] == before
            and all(
                span.get("queued", span["start"]) >= parent["timings"]["elapsed"]
                for span in current[len(before) :]
            ),
            "branch timing differs",
        )
    usage, prior = report["usage"], parent["usage"]
    require(
        all(usage.get(k) == prior.get(k) for k in ("identity", "max_tokens", "test_double")),
        "model identity differs",
    )
    if not prior.get("test_double"):
        require(usage["requests"][: prior["calls"]] == prior["requests"], "earlier usage differs")
    return days, extra


def _notice(db, extra, events, roster):
    if not extra:
        return None
    day, team, body = extra[0]
    lead = notice_lead(db, roster, [team, body])
    expected = dict(id=-day, sender=None, description=body)
    shown = []
    for e in events:
        for row in e.get("view", {}).get("notifications", {}).get("changes", []):
            if row["id"] == -day and row["sender"] is None:
                require(
                    e["uid"] == lead and row == expected and e["day"] >= day,
                    "branch notice leaked or changed",
                )
                shown.append(
                    dict(
                        day=e["day"],
                        round=e["round"],
                        status=e["status"],
                        project=e.get("plan", {}).get("project"),
                    )
                )
    require(
        db.execute(
            "SELECT uid,description FROM notification WHERE id=? AND sender IS NULL", (-day,)
        ).fetchone()
        == (lead, body),
        "missing opening notice",
    )
    return dict(day=day, project=team, recipient=lead, text=body, observations=shown)


def _carryover(db, day):
    # Only count text delivered to a successful assistant turn. Opening a catalog
    # does not count. Repeated reads count once per reader and exact version.
    contacts = list(
        db.execute(
            """
        SELECT c.channel,c.author,e.uid,e.citation,min(a.day)
        FROM source_event e JOIN channel_record c USING(citation)
        JOIN service_action a ON e.delegation=a.delegation_id AND e.action=a.ordinal
        WHERE e.kind='channel' AND c.day<=? AND a.day>?
        GROUP BY c.channel,c.author,e.uid,e.citation ORDER BY min(a.seq)""",
            (day, day),
        )
    )
    follow_on = list(
        db.execute(
            """
        SELECT a.tool,count(DISTINCT a.seq) FROM service_action w
        JOIN service_source s USING(object_key,version) JOIN service_action a ON a.seq=s.seq
        WHERE w.day<=? AND a.day>? AND w.outcome='write' AND s.relation='returned'
        AND a.tool IN ('read_code','read_pull','read_issue') GROUP BY a.tool""",
            (day, day),
        )
    )
    material = db.execute(
        """
        SELECT count(*) FROM (SELECT DISTINCT uid,e.citation FROM source_event e
        JOIN service_action a ON e.delegation=a.delegation_id AND e.action=a.ordinal
        JOIN business_publication p ON p.ref=e.citation
        WHERE e.kind='material' AND p.day<=? AND a.day>?)""",
        (day, day),
    ).fetchone()[0]
    return dict(
        prior_publication_contacts=material,
        prior_channel_contacts=Counter(r[0] for r in contacts),
        prior_peer_channel_contacts=Counter(r[0] for r in contacts if r[1] != r[2]),
        git_reads_of_prior_writes=dict(follow_on),
        pending_then_delivered=db.execute(
            """
            SELECT count(*) FROM business_response r JOIN service_action a ON r.trigger_seq=a.seq
            JOIN business_publication p ON p.ref=r.ref WHERE a.day<=? AND p.day>?""",
            (day, day),
        ).fetchone()[0],
    )


def _branch(snapshot, parent, anchor, path):
    verified = normal.verify(path)
    require(
        verified == json.loads((path / "verification.json").read_bytes()), "recorded replay differs"
    )
    report = normal.read_report(path)
    days, extra = _prefix(parent, report, anchor)
    checkpoint.check_progress(path, report)
    with (path / "progress.jsonl").open("rb") as stream:
        saved = (snapshot / "progress.jsonl").read_bytes()
        require(stream.read(len(saved)) == saved, "branch rewrote prior progress")
    check_timeline(report)
    suffix = report["run"]["events"][len(parent["run"]["events"]) :]
    events = [e for e in suffix if e.get("kind") != "meeting"]
    jobs = [e["job"] for e in events if "job" in e]
    opts, start = report["options"], anchor["day"]
    require(
        Counter((e["day"], e["round"], e["uid"]) for e in events)
        == Counter(
            (day, turn, uid)
            for day in range(start + 1, opts["days"] + 1)
            for turn in range(1, opts["rounds"] + 1)
            for uid in opts["roster"]
        )
        and all(e["day"] > start for e in suffix),
        "incorrect continuation length",
    )
    with closing(open_snapshot(path / "final.sqlite3")) as db:
        if "coordination" in opts:
            check_visibility(db, report["run"]["events"])
        if "support_from" in opts:
            with closing(open_snapshot(snapshot / "origin/day0.sqlite3")) as original:
                check_publications(
                    db,
                    original,
                    opts["days"],
                    opts["rounds"],
                    report["run"]["events"],
                    ongoing_from=opts["enterprise_from"],
                    branch_materials=opts.get("branch_materials", ()),
                    support_from=opts["support_from"],
                )
        receipts = Counter(
            t
            for (t,) in db.execute(
                """SELECT tool FROM service_action WHERE day>? AND outcome='write'
                   AND delegation_id NOT GLOB 'M[0-9]*-*-minutes-*'""",
                (start,),
            )
        )
        return dict(
            path=str(path),
            **(
                {"branch_materials": [r for r in opts["branch_materials"] if r["day"] > start]}
                if "branch_materials" in opts
                else {}
            ),
            **coordination(db, report, after=start),
            **(
                {"fresh_context_from": opts["fresh_context_from"]}
                if "fresh_context_from" in opts
                else {}
            ),
            **({"enterprise_from": opts["enterprise_from"]} if "enterprise_from" in opts else {}),
            **(
                {"project_state_from": opts["project_state_from"]}
                if "project_state_from" in opts
                else {}
            ),
            **(
                {"meeting_results_from": opts["meeting_results_from"]}
                if "meeting_results_from" in opts
                else {}
            ),
            **{k: opts[k] for k in ("support_from", "evidence_scope_from") if k in opts},
            **({"guidance": opts["guidance"][-1][1]} if opts.get("guidance") else {}),
            days=days,
            last_day=opts["days"],
            database=verified["database"],
            trace=verified["trace"],
            release=_meta(db, "harness_release"),
            review_receipts_from=opts.get("review_receipts_from"),
            format_retry_from=opts.get("format_retry_from"),
            format_retries=Counter(k for e in events for k in e.get("format_retries", [])),
            notice=_notice(db, extra, events, opts["roster"]),
            opportunities=len(events),
            status=Counter(e["status"] for e in events),
            users=len({j["employee"] for j in jobs}),
            delegations=len(jobs),
            tool_calls=sum(len(j["records"]) for j in jobs),
            confirmed=sum(r["ok"] for j in jobs for r in j["records"]),
            writes=receipts,
            carryover=_carryover(db, start),
            duration=round(report["timings"]["elapsed"] - parent["timings"]["elapsed"], 3),
            model={
                k: report["usage"][k] - parent["usage"][k]
                for k in ("calls", "completed", "failed", "reported_tokens")
                if k in parent["usage"]
            },
        )


def audit(snapshot, paths):
    snapshot, paths = Path(snapshot), [Path(p) for p in paths]
    require(
        paths and len({p.resolve() for p in paths}) == len(paths), "duplicate or empty branches"
    )
    source = checkpoint.verify(snapshot)
    parent = normal.read_report(snapshot)
    branches = [_branch(snapshot, parent, source["boundary"], path) for path in paths]
    require(
        len({r.get("enterprise_from") for r in branches}) == 1, "different enterprise protocols"
    )
    require(
        len({r.get("fresh_context_from") for r in branches}) == 1,
        "different assistant context protocols",
    )
    require(
        len({r.get("project_state_from") for r in branches}) == 1,
        "different project state protocols",
    )
    require(
        len({r.get("meeting_results_from") for r in branches}) == 1,
        "different meeting outcome protocols",
    )
    require(len({r.get("support_from") for r in branches}) == 1, "different support protocols")
    require(
        len({r.get("evidence_scope_from") for r in branches}) == 1,
        "different evidence scope protocols",
    )
    require(len({r["days"] for r in branches}) == 1, "different continuation lengths")
    require(len({"coordination" in r for r in branches}) == 1, "different work request protocols")
    require(len({"guidance" in r for r in branches}) == 1, "different guidance protocols")
    if "guidance" in branches[0]:
        require(
            len({r["coordination"]["mode"] for r in branches}) == 1,
            "different meeting modes in guidance comparison",
        )
        notices = [r["notice"] for r in branches]
        require(
            len({(n["project"], n["text"]) if n else None for n in notices}) == 1,
            "different notices in guidance comparison",
        )
    if len({digest(r.get("branch_materials", [])) for r in branches}) > 1:
        require(
            len(
                {
                    (r.get("guidance"), r.get("coordination", {}).get("mode"), digest(r["notice"]))
                    for r in branches
                }
            )
            == 1,
            "material comparison also changed guidance, meetings or lead notice",
        )
    require(len({r["review_receipts_from"] for r in branches}) == 1, "different review protocols")
    require(len({r["format_retry_from"] for r in branches}) == 1, "different retry protocols")
    return dict(
        verified=True, snapshot=digest(source), boundary=source["boundary"], branches=branches
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("snapshot", type=Path)
    p.add_argument("branches", nargs="+", type=Path)
    args = p.parse_args()
    print(json.dumps(audit(args.snapshot, args.branches), ensure_ascii=False, indent=2))
