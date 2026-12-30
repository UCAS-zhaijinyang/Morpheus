"""Read-only analysis of a verified run. No decisions, service calls or business writes."""

from contextlib import closing
from pathlib import Path

from .simulation import company, experience, improvements, meetings, normal, reporting
from .simulation.snapshot import _meta, open_snapshot, fingerprint
from .simulation.storage import digest, require
from .world import arrivals, citations, events, feedback, reuse


def evaluate(folder):
    folder = Path(folder)
    return analyze_verified(folder, normal.verify(folder))


def continuation(events):
    """Count an employee/project/day once. A later delegation need not resolve a note."""
    last_edited, visible, delegated = {}, set(), set()
    for event in events:
        uid, day = event["uid"], event["day"]
        for team in event.get("view", {}).get("follow_ups", {}):
            if last_edited.get((uid, team), day) < day:
                visible.add((uid, team, day))
                if event.get("job", {}).get("work_id") == team:
                    delegated.add((uid, team, day))
        plan = event.get("plan", {})
        if "follow_up" in event.get("review", plan):
            last_edited[uid, plan["project"]] = day
    return dict(visible_prior_notes=len(visible), same_project_delegations=len(delegated))


def shared_work(db, records, after=0, through=None):
    """Count new project versions and direct grants with subsequent exact body reads."""
    jobs = {
        e["job"]["delegation_id"]: e["job"]
        for e in records
        if "job" in e
        and e.get("kind") != "meeting"
        and e["day"] > after
        and (through is None or e["day"] <= through)
    }
    projects, shares, peer_reads, recipient_reads = {}, set(), set(), set()
    for job, ordinal, uid, tool, ref in db.execute(
        """SELECT a.delegation_id,a.ordinal,a.employee,a.tool,e.citation
           FROM service_action a LEFT JOIN source_event e ON e.delegation=a.delegation_id
             AND e.action=a.ordinal AND e.uid=a.employee AND e.kind IN ('channel','written')
           WHERE a.day>? AND (? IS NULL OR a.day<=?) AND a.outcome IN ('write','read')
             AND a.tool IN ('write_workspace','edit_document','share_workspace',
                            'read_workspace','read_document') ORDER BY a.seq""",
        (after, through, through),
    ):
        if job not in jobs:
            continue
        if tool == "share_workspace":
            value = jobs[job]["records"][ordinal - 1]["result"]
            if value["recipient"] != uid:
                shares.add((value["recipient"], value["ref"]))
        elif not ref:
            continue
        elif tool in ("edit_document", "write_workspace"):
            if ref.startswith(("doc:", "file:project/")):
                projects[ref] = uid
        else:
            if ref in projects and projects[ref] != uid:
                peer_reads.add(ref)
            if (uid, ref) in shares:
                recipient_reads.add((uid, ref))
    return dict(
        project_versions=len(projects),
        peer_read_versions=len(peer_reads),
        direct_shares=len(shares),
        recipient_reads=len(recipient_reads),
    )


def coordination_outcomes(db, records, after=0):
    """Count confirmed observations, distinct versions, and new releases in this window."""
    contacts = list(
        db.execute(
            """SELECT e.uid,e.citation,s.day,min(a.day),c.author
           FROM source_event e JOIN project_session s ON s.minutes_ref=e.citation
           JOIN channel_record c USING(citation)
           JOIN service_action a ON e.delegation=a.delegation_id AND e.action=a.ordinal
           WHERE e.kind='channel' AND a.day>? GROUP BY e.uid,e.citation""",
            (after,),
        )
    )
    jobs = [
        e["job"] for e in records if e["day"] > after and "job" in e and e.get("kind") != "meeting"
    ]
    versions = {}
    for job in jobs:
        for row in job["records"]:
            if row["ok"] and row["tool"] in ("publish_component", "review_memory"):
                result = row["result"]
                if version := result.get("release"):
                    versions[version] = (result["component"], job["employee"])
    changes = []
    for version, (component, publisher) in versions.items():
        pinned = [j for j in jobs if j["origins"][component]["published_in"] == version]

        def exercised(job):
            if component == "Prompt":
                return job["prompt_observed"]
            return any(r["component"] == component and r["ok"] for r in job["records"])

        observed = [j for j in pinned if exercised(j)]
        changes.append(
            dict(
                release=version,
                component=component,
                publisher=publisher,
                pinned=len(pinned),
                activated=len(observed),
                peers=sorted({j["employee"] for j in observed if j["employee"] != publisher}),
            )
        )
    return dict(
        minutes_reader_versions=len(contacts),
        peer_minutes_reader_versions=sum(u != author for u, _, _, _, author in contacts),
        prior_minutes_reader_versions=sum(d <= after for _, _, d, _, _ in contacts),
        shared_work=shared_work(db, records, after=after),
        published_components=changes,
    )


def analyze_verified(folder, verification):
    with closing(open_snapshot(folder / "final.sqlite3")) as db:
        require(fingerprint(db) == verification["database"], "database changed after verification")
        incident = company.has_incident(db)
        findings = citations.assessments(db) if incident else []
        result = dict(
            trace=verification["trace"],
            scenario="incident" if incident else "normal",
            publications=events.summary(db) if incident else None,
            assessments=findings,
            collaboration=citations.summary(db, findings),
        )
        cfg = _meta(db, "normal_config")
        if "growth" in cfg:
            report = normal.read_report(folder)
            require(
                report["run"]["database"] == verification["database"]
                and digest(report["run"]["events"]) == verification["trace"],
                "unexpected report",
            )
            result.update(
                scenario="growth",
                publications=arrivals.summary(db),
                work_products=reuse.summary(db, report),
                publication_contacts=arrivals.contacts(db),
                continuation=continuation(report["run"]["events"]),
            )
            if report["options"].get("coordination"):
                result["coordination"] = dict(
                    meetings=meetings.summary(db, report["run"]["events"]),
                    outcomes=coordination_outcomes(db, report["run"]["events"]),
                )
                if "enterprise_from" in report["options"]:
                    result["coordination"]["improvements"] = improvements.summary(db)
            if "operations" in cfg:
                result["engineering"] = reporting.summary(report["run"]["events"])
                if cfg["operations"].get("learning"):
                    result["learning"] = experience.learning_summary(db)
                if "feedback" in cfg["operations"]:
                    result["feedback"] = feedback.summary(db)
        return result
