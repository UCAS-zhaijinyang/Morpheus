"""Read-only analysis of a verified run. No decisions, service calls or business writes."""

from contextlib import closing
from pathlib import Path

from .simulation import company, experience, meetings, normal, reporting, requests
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
                    requests=requests.summary(db),
                )
            if "operations" in cfg:
                result["engineering"] = reporting.summary(report["run"]["events"])
                if cfg["operations"].get("learning"):
                    result["learning"] = experience.learning_summary(db)
                if "feedback" in cfg["operations"]:
                    result["feedback"] = feedback.summary(db)
        return result
