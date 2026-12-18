"""Bounded-memory aggregation for the scheduled-v2 exporter (chronological CSVs)."""

import csv
import json
import sys
from collections import Counter
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

from . import person_day as pd
from .person_day_inputs import _check_coordinates, _required_tables


def publish_days(root, manifest, output_dir, view):
    csv.field_size_limit(sys.maxsize)
    destination = Path(output_dir) if output_dir else root / "person_day_dataset"
    destination.mkdir(parents=True, exist_ok=True)
    activities = pd._read_csv(root / "employee_day.csv")
    positions = {row["trace_id"]: i for i, row in enumerate(activities)}
    if len(positions) != len(activities) or len(activities) != manifest["events"]:
        raise ValueError("duplicate or missing activity")
    expected = pd._expected_days(manifest)
    grouped = {k: [] for k in expected}
    for row in activities:
        grouped[pd._person_key(row)].append(row)
    if [r["trace_id"] for rows in grouped.values() for r in rows] != list(positions):
        raise ValueError("out-of-order activity export")
    if len(expected) != len(grouped):
        raise ValueError("repeated calendar day")
    sources = {
        name: pd._read_csv(root / name) for name in ("file.csv", "http.csv", "surface_writes.csv")
    }
    modalities = pd._modality_index(sources) if view == "provenance" else {}
    writes = pd._surface_write_index(sources) if view == "provenance" else {}
    native_edits = pd._native_edits(manifest, {**sources, "employee_day.csv": activities}, view)
    from .editor_log import TABLE, read_sessions
    sessions = read_sessions(root, manifest, native_edits, activities) if view == "provenance" else {}
    recording = manifest["recording"]
    missing = {
        (d["employee_id"], int(d["week"]), d["date"]) for d in manifest.get("missing_employee_days", [])
    }
    if {k for k, v in grouped.items() if not v} != missing or len(missing) != manifest["missing_days"]:
        raise ValueError("missing employee-day not accounted for")
    result = dict(
        run_id=manifest["run_id"],
        recording=recording,
        view=view,
        person_days=len(expected),
        complete_person_days=len(expected) - len(missing),
        missing_person_days=len(missing),
        unknown_person_days=0,
        activities=len(positions),
        output_dir=str(destination),
        observation_file=str(destination / "person_day.csv"),
        label_file=str(destination / "person_day_labels.csv"),
        jsonl_file=str(destination / "person_day.jsonl"),
    )
    counts = Counter({"employee_day.csv": len(activities)})
    with TemporaryDirectory(dir=destination.parent, prefix=".stream-") as tmp:
        stage = Path(tmp)
        with ExitStack() as stack:
            tables = [t for t in _required_tables(root, manifest) if t != "employee_day.csv"]
            readers = {
                t: csv.DictReader(stack.enter_context((root / t).open(newline="", encoding="utf-8")))
                for t in tables
            }
            heads = {t: next(r, None) for t, r in readers.items()}

            def writer(filename, fields):
                f = stack.enter_context((stage / filename).open("w", newline="", encoding="utf-8"))
                w = csv.DictWriter(f, fields, extrasaction="ignore")
                w.writeheader()
                return w

            summary = writer("person_day.csv", pd.PERSON_DAY_FIELDS)
            truth = writer("person_day_labels.csv", pd.LABEL_FIELDS)
            nested = stack.enter_context((stage / "person_day.jsonl").open("w", encoding="utf-8"))
            required = {"final_schedule.csv", pd.LABEL_TABLE}
            if recording == "full":
                required.add("effect.csv")
            needed = {
                name
                for name, key in [*pd._EVENT_TABLES.items(), *pd._MODALITY_TABLES]
                if key in pd._TIER_VIEWS[view]
            } | required
            for (user, week, day), rows in grouped.items():
                items = []
                for index, act in enumerate(rows):
                    if int(act["schedule_index"]) != index:
                        raise ValueError("non-contiguous schedule")
                    trace = act["trace_id"]
                    indexed = {}
                    for t in tables:
                        records = []
                        while heads[t] and heads[t].get("trace_id") == trace:
                            row = heads[t]
                            _check_coordinates(t, row, act)
                            if t in needed:
                                records.append({k: pd._decode(v, k) for k, v in row.items()})
                            counts[t] += 1
                            heads[t] = next(readers[t], None)
                        if t in required and len(records) != 1:
                            raise ValueError(f"{t}: expected one row per activity")
                        if records:
                            indexed[t] = {trace: records}
                    items.append(
                        pd._activity_record(
                            act,
                            indexed["final_schedule.csv"][trace][0],
                            indexed[pd.LABEL_TABLE][trace][0],
                            indexed,
                            recording,
                            view,
                            modalities,
                            writes,
                            native_edits, sessions,
                        )
                    )
                ident = dict(
                    person_day_id=f"{user}/week_{week}/{day}",
                    source_run_id=manifest["run_id"],
                    employee_id=user,
                    week=week,
                    date=day,
                )
                public = dict(
                    schema_version="morpheus.person_day.v1",
                    **ident,
                    recording=recording,
                    status="complete" if rows else "missing",
                    summary=pd._summary({"activities": items}),
                )
                summary.writerow({**public, **{k: pd._cell(v) for k, v in public["summary"].items()}})
                labels = pd._label_summary(items, user)
                truth.writerow({**ident, "status": labels["status"], "steps": pd._cell(labels["steps"])})
                for item in items:
                    del item["labels"]
                nested.write(
                    json.dumps(
                        dict(**public, activities=items), ensure_ascii=False, separators=(",", ":")
                    )
                    + "\n"
                )
            if any(heads.values()):
                raise ValueError("orphaned or out-of-order CSV row")
            counts["surface_writes.csv"] = len(sources["surface_writes.csv"])
            if manifest.get("operations"):
                counts[TABLE] = (sum(map(len, sessions.values())) if view == "provenance"
                                 else len(pd._read_csv(root / TABLE)))
            if any(counts[t] != n for t, n in manifest["csv_exports"].items()):
                raise ValueError("CSV count differs from run manifest")
        pd._finish_manifest(result, manifest, stage / "person_day.jsonl")
        (stage / "person_day_manifest.json").write_text(json.dumps(result, indent=2) + "\n")
        for path in stage.iterdir():
            path.replace(destination / path.name)
    return result
