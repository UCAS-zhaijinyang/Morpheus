"""Export complete reader-days with a verified cross-employee component interaction.

The public event log and the public day file must describe the same run. A
publisher identifies the source of a record, never the cause of a decision.
Evidence belongs in the audit sidecar, outside the detector's day input.
"""

# ruff: noqa: E402
import argparse
from collections import Counter, defaultdict
import gzip
from hashlib import sha256
import json
from pathlib import Path
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from experiments.itd_blind.enterprise import sanitize
from experiments.itd_blind.public import digest
from morpheus.enterprise.audit import day_date, encode
from morpheus.enterprise.identity import CORE_SURFACES, core_surface
from scripts.audit_entity_dependencies import audit_public, require


def _surface(edge):
    """Only a dispatched tool qualifies. A named directory record is structured knowledge."""
    surface = core_surface(edge["entity_type"])
    if edge["evidence"] == "returned_record" and surface in ("rag", "skill", "memory"):
        return surface
    if edge["evidence"] == "tool_description" and surface == "tool":
        return surface
    return None


class _Index:
    """Store only per-activity digests and coverage sets across the two public streams."""

    def __init__(self, evidence):
        self.evidence = evidence
        self.organization = None
        self.expected = defaultdict(list)
        self.dates = {}
        self.days = {surface: set() for surface in CORE_SURFACES}
        self.counts = Counter()
        self.entities = defaultdict(Counter)
        self.selected = set()
        self.cross_day = set()
        self.event_digest = sha256()
        self.evidence_digest = sha256()

    def observe(self, day, events, uses):
        first = events[0]
        t = first["trace"]
        self.organization = t["organization_id"]
        key = t["employee_id"], day
        date = day_date(SimpleNamespace(week=t["week"], day=t["date"]))
        require(self.dates.setdefault(day, date) == date, "Inconsistent day date")
        task = dict(
            task=first["task"],
            time=first["time"],
            activity=first["data"]["text"],
            events=events,
        )
        fingerprint = digest(task)
        self.expected[key].append(fingerprint)
        self.event_digest.update(bytes.fromhex(fingerprint))
        for edge in uses:
            surface = _surface(edge)
            if not surface:
                continue
            self.selected.add(key)
            self.days[surface].add(key)
            self.counts[surface] += 1
            identity = surface, edge["entity_type"], edge["entity_id"], edge["resource"]
            self.entities[identity][edge["revision"]] += 1
            if edge["source_ordinal"] < day:
                self.cross_day.add(key)
            # The raw type and service preserve the distinction between a
            # structured entry, a knowledge search, and a tool dispatch.
            record = dict(
                surface=surface,
                publisher_id=edge["author"],
                **{k: v for k, v in edge.items() if k != "author"},
            )
            line = (encode(record) + "\n").encode()
            self.evidence.write(line)
            self.evidence_digest.update(line)

    def write_entities(self, stream, report):
        """Keep only observed editions. Unused versions stay in the source log."""
        checksum = sha256()
        counts = Counter()
        for (surface, kind, uid, resource), uses in sorted(self.entities.items()):
            counts[surface] += 1
            row = dict(
                organization_id=self.organization,
                surface=surface,
                entity_type=kind,
                entity_id=uid,
                resource=resource,
                revisions=sorted(uses),
                evidence_count=uses.total(),
            )
            raw = (encode(row) + "\n").encode()
            stream.write(raw)
            checksum.update(raw)
        report["observed_entities"] = len(self.entities)
        for surface, values in report["by_surface"].items():
            values["observed_entities"] = counts[surface]
        report["uncompressed_sha256"]["entities"] = checksum.hexdigest()

    def copy_days(self, incoming, outgoing):
        source, selected = sha256(), sha256()
        total = len(self.expected)
        for raw in incoming:
            source.update(raw)
            day = sanitize(json.loads(raw))
            key = day["user"], day["day"]
            require(
                type(day["day"]) is int
                and key in self.expected
                and day["date"] == self.dates[day["day"]]
                and [digest(t) for t in day["tasks"]] == self.expected.pop(key),
                "Duplicate, unexpected or inconsistent public employee-day",
            )
            if key in self.selected:
                outgoing.write(raw)
                selected.update(raw)
        require(not self.expected, "Missing public employee-days")
        return dict(
            protocol="cross-employee-interactions-v1",
            organization_id=self.organization,
            employee_days=total,
            selected_employee_days=len(self.selected),
            coverage=len(self.selected) / total,
            cross_day_employee_days=len(self.cross_day),
            evidence_count=self.counts.total(),
            by_surface={
                name: dict(
                    employee_days=len(days),
                    coverage=len(days) / total,
                    evidence_count=self.counts[name],
                )
                for name, days in self.days.items()
            },
            ordered_task_digest=self.event_digest.hexdigest(),
            uncompressed_sha256=dict(
                source_days=source.hexdigest(),
                selected_days=selected.hexdigest(),
                evidence=self.evidence_digest.hexdigest(),
            ),
        )


def export_subset(run, out, *, compress=False):
    """Write a new directory. Validate every day, even one without a qualifying use."""
    public = Path(run) / "public"
    out = Path(out)
    if out.resolve().is_relative_to(public.resolve()):
        raise ValueError("Keep the subset outside the public source directory")
    source = public / "person_agent_day.jsonl"
    suffix = ".gz" if compress else ""
    records = out / ("person_agent_day.jsonl" + suffix)
    evidence = out / ("evidence.jsonl" + suffix)
    entities = out / ("entities.jsonl" + suffix)
    summary = out / "summary.json"

    def output(path):
        return gzip.open(path, "xb", compresslevel=1) if compress else path.open("xb")

    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    try:
        with output(evidence) as sidecar:
            index = _Index(sidecar)
            public_report = audit_public(Path(run), on_activity=index.observe)
        with (
            (
                source.open("rb")
                if source.exists()
                else gzip.open(str(source) + ".gz", "rb")
            ) as incoming,
            output(records) as outgoing,
        ):
            report = index.copy_days(incoming, outgoing)
        with output(entities) as stream:
            index.write_entities(stream, report)
        report.update(
            compressed=compress,
            activities=public_report["summary"]["activities"],
            events=public_report["summary"]["events"],
        )
        with summary.open("x") as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        return report
    except BaseException:
        for path in (records, evidence, entities, summary):
            path.unlink(missing_ok=True)
        out.rmdir()
        raise


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("run", type=Path, help="one company run with a public/ directory")
    cli.add_argument("--out", required=True, type=Path, help="new subset directory")
    cli.add_argument("--compress", action="store_true", help="gzip the JSONL files")
    args = cli.parse_args()
    print(
        json.dumps(export_subset(args.run, args.out, compress=args.compress), indent=2)
    )


if __name__ == "__main__":
    main()
