"""Publish a blinded native 3 x 5,000 release. No shadow labels or inferred edits."""

import argparse
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from src.morpheus.recording import business_events
from . import public
from .audit import FORBIDDEN


_VERSIONS = {
    "generation_protocol": "activity-actions-v3",
    "revision_model": "scheduled-v2",
    "clock_model": "public-events-v1",
}
_MODEL_FIELDS = ("agent_model", "agent_provider", "agent_reasoning_effort")
_MIGRATION_FIELDS = {
    "migration",
    "migration_protocol",
    "target_protocol",
    "source_sha256",
}
_CALENDAR = [
    {"week": week, "date": day} for week in range(1, 11) for day in public.WEEK
]


def inspect_run(run):
    """Check both native manifests before the exporter streams and hashes the JSONL."""
    source = json.loads((run / "manifest.json").read_text())
    folder = run / "person_day_dataset"
    days = json.loads((folder / "person_day_manifest.json").read_text())
    if not isinstance(source, dict) or not isinstance(days, dict):
        raise ValueError("expected native run and person-day manifests")
    for manifest in (source, days):
        if (
            _MIGRATION_FIELDS.intersection(manifest)
            or manifest.get("model_inference") is False
        ):
            raise ValueError("migrated records cannot be published as native")
        for field, version in _VERSIONS.items():
            if manifest.get(field) != version:
                raise ValueError(f"unexpected or missing native {field}")
    if (
        source.get("status") != "completed"
        or source.get("execution_chain") != "employee_agent"
        or source.get("recording") != "full"
        or source.get("agent_backend") != "tinyagent"
        # The generator writes this only for class replay.
        or "decision_batch" in source
        or any(
            not isinstance(source.get(key), str) or not source[key].strip()
            for key in ("agent_model", "agent_provider", "organization_id", "run_id")
        )
        or "agent_reasoning_effort" not in source
        or (
            source["agent_reasoning_effort"] is not None
            and not isinstance(source["agent_reasoning_effort"], str)
        )
    ):
        raise ValueError("expected a completed, full, non-stub native edition run")
    if (
        source["run_id"] != days.get("run_id")
        or source.get("person_day_dataset") != days
        or days.get("recording") != "full"
        or days.get("view") != "provenance"
        or not isinstance(days.get("sha256"), str)
        or not re.fullmatch(r"[0-9a-f]{64}", days["sha256"])
    ):
        raise ValueError("mixed or unbound native person-day manifest")
    employees = source.get("employees")
    if (
        not isinstance(employees, list)
        or not all(isinstance(u, str) and u for u in employees)
        or len(employees) != 100
        or len(set(employees)) != 100
        or source.get("calendar") != _CALENDAR
        or source.get("missing_days") != 0
        or source.get("missing_employee_days") != []
        or days.get("person_days") != 5000
        or days.get("complete_person_days") != 5000
        or days.get("missing_person_days") != 0
        or days.get("unknown_person_days") != 0
        or type(days.get("activities")) is not int
        or days["activities"] < 5000
        or source.get("events") != days["activities"]
    ):
        raise ValueError(
            "expected complete native 100 x 50 coverage and matching activity counts"
        )
    journal = business_events.checked(run, source)
    if journal:
        assignments = source.get("business_departments")
        ordinals = {str(i) for i in range(len(_CALENDAR))}
        if (
            not isinstance(assignments, dict)
            or set(assignments) != set(employees)
            or any(
                not isinstance(by_day, dict)
                or set(by_day) != ordinals
                or any(
                    v is not None and not isinstance(v, str) for v in by_day.values()
                )
                for by_day in assignments.values()
            )
        ):
            raise ValueError("incomplete or malformed business department coverage")
    elif "business_departments" in source:
        raise ValueError("unbound business department assignments")
    return source


def publish(runs):
    root = public.ROOT / "output/morpheus/native-v3"
    sources = {o: inspect_run(runs[o]) for o in public.ORGS}
    if len({s["run_id"] for s in sources.values()}) != len(sources):
        raise ValueError("repeated run across scenes")
    if len({tuple(s[k] for k in _MODEL_FIELDS) for s in sources.values()}) != 1:
        raise ValueError(
            "mixed generation model, provider or reasoning effort across scenes"
        )
    for org, source in sources.items():
        expected = json.loads(
            (
                public.ROOT / "experiment_schedules" / org / "scenario_manifest.json"
            ).read_text()
        )
        if expected["company_id"] != source["organization_id"]:
            raise ValueError("run assigned to a different organization")
    streams = [bool(s.get("operations")) for s in sources.values()]
    if any(streams):
        if not all(streams):
            raise ValueError("cannot mix console records and historical runs")
        from .operations_release import publish as publish_operations

        return publish_operations(runs, sources)
    if root.exists():
        raise FileExistsError(f"preserve the existing native release: {root}")
    root.parent.mkdir(parents=True, exist_ok=True)
    # Standalone publisher only. Restore the legacy exporter's source even if rejected.
    previous = public.BUNDLE
    with TemporaryDirectory(dir=root.parent) as tmp:
        stage = Path(tmp) / "release"
        stage.mkdir()
        try:
            public.BUNDLE = stage
            for org, source in sources.items():
                (stage / org).symlink_to(runs[org].resolve(), target_is_directory=True)
                public.export(org, stage / "public")
                if source.get("business_events"):
                    events = business_events.checked(runs[org], source)
                    metadata = stage / "public" / f"{org}.json"
                    meta = json.loads(metadata.read_text())
                    if {r["department"] for r in events} - {
                        r["department"] for r in meta["roles"]
                    }:
                        raise ValueError("unrecognized business event department")
                    if public.SECRET.search(public.compact(events)):
                        raise ValueError("unsafe business event data")
                    meta.update(
                        business_events=source["business_events"],
                        business_assignments=public.digest(
                            source["business_departments"]
                        ),
                    )
                    public.write(metadata, meta)
                db = public.Corpus(org, folder=stage / "public")
                try:
                    if (
                        db.users != sorted(source["employees"])
                        or db.meta["run"] != source["run_id"]
                        or db.meta["source"] != source["person_day_dataset"]["sha256"]
                    ):
                        raise ValueError(
                            "export does not match the inspected native run"
                        )
                    seen = set()
                    for (raw,) in db.con.execute("SELECT content FROM edits"):
                        edit = json.loads(raw)
                        k = (edit["object"], edit["revision"])
                        if k in seen or type(k[1]) is not int or k[1] < 1:
                            raise ValueError("invalid native object edition")
                        seen.add(k)
                    for (raw,) in db.con.execute("SELECT payload FROM days"):
                        if FORBIDDEN.search(raw) or public.SECRET.search(raw):
                            raise ValueError("unexpected private field in blind export")
                finally:
                    db.con.close()
            public.write(
                stage / "release.json",
                {
                    o: dict(
                        source=s["run_id"],
                        backend=s["agent_backend"],
                        model=s["agent_model"],
                        provider=s["agent_provider"],
                        reasoning_effort=s["agent_reasoning_effort"],
                        sha256=s["person_day_dataset"]["sha256"],
                        routine_edits=s.get("routine_edits", 0),
                        **_VERSIONS,
                    )
                    for o, s in sources.items()
                },
            )
            stage.rename(root)
        finally:
            public.BUNDLE = previous
    return root


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    for org in public.ORGS:
        parser.add_argument("--" + org, type=Path, required=True)
    print(publish(vars(parser.parse_args())))
