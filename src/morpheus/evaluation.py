"""Read-only analysis of a verified run. No decisions, service calls or business writes."""

from contextlib import closing
from pathlib import Path

from .simulation import company, normal
from .simulation.snapshot import open_snapshot, fingerprint
from .simulation.storage import require
from .world import citations, events


def evaluate(folder):
    folder = Path(folder)
    return analyze_verified(folder, normal.verify(folder))


def analyze_verified(folder, verification):
    with closing(open_snapshot(folder / "final.sqlite3")) as db:
        require(fingerprint(db) == verification["database"], "database changed after verification")
        incident = company.has_incident(db)
        findings = citations.assessments(db) if incident else []
        return dict(
            trace=verification["trace"],
            scenario="incident" if incident else "normal",
            publications=events.summary(db) if incident else None,
            assessments=findings,
            collaboration=citations.summary(db, findings),
        )
