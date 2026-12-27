"""Audit an ordered public enterprise log without loading labels or model decisions."""

# ruff: noqa: E402
import argparse
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from itertools import groupby
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from morpheus.enterprise.handoffs import (
    DEPENDENCIES,
    dependency_evidence,
    original_primary,
    review_evidence,
    source_observed,
)


@dataclass(frozen=True)
class _Publication:
    entity: dict
    data: dict
    project: str
    writer: str | None
    day: int


class PublicationHistory:
    """Reconstruct committed workspace editions from the public log alone."""

    def __init__(self):
        self._clocks = {}
        self._current = {}
        self.active_audience_replacements = 0

    def observe(self, row, activity, day):
        """Validate a publication or read and return its published edition."""
        trace, entity, data = row["trace"], row["entity"], row["data"]
        ref, revision = row["ref"], entity["revision"]
        key = trace.get("organization_id"), entity["entity_id"]
        if (
            row["action"] == "read"
            and "audience" not in data
            and key not in self._clocks
        ):
            return None  # Policy, articles, receipts and other non-workspace reads.
        if not activity or any(
            trace.get(k) != activity["trace"].get(k)
            for k in ("organization_id", "trace_id", "employee_id")
        ):
            raise ValueError(f"Wrong activity for workspace record at {ref}")
        user, project = trace["employee_id"], activity["data"]["project"]
        if "workspaces" in activity["data"]:
            # A direct lookup can read another joined project. Resolve the
            # originating project independently of the current task.
            projects = activity["data"]["workspaces"]
            if key in self._clocks:
                project = self._clocks[key].project
            elif data.get("audience_type") == "project":
                project = data.get("audience")
            if project not in projects:
                raise ValueError(f"Unjoined project at {ref}")
        if not data.get("audience") or type(revision) is not int:
            raise ValueError(f"Invalid workspace record at {ref}")
        if row["action"] == "publish":
            # Older logs used untyped audiences in a single name space.
            recipient = data["audience"]
            kind = data.get(
                "audience_type", "project" if recipient == project else "employee"
            )
            prior = self._clocks.get(key)
            if (
                data.get("status") != "ok"
                or revision != (prior.entity["revision"] + 1 if prior else 1)
                or (prior and entity["entity_type"] != prior.entity["entity_type"])
                or (prior and project != prior.project)
                or row["service"] not in ("employee", "workspace")
                or kind not in ("employee", "project")
                or (kind == "project" and recipient != project)
                or type(data.get("valid_workdays")) is not int
                or data["valid_workdays"] < 1
            ):
                raise ValueError(f"Broken publication history at {ref}")
            published = _Publication(
                entity,
                {k: v for k, v in data.items() if k != "status"},
                project,
                user if row["service"] == "employee" else None,
                day,
            )
            if prior and "audience_type" not in prior.data:
                # Old untyped histories had a single head even if the audience
                # changed. Do not reinterpret them as independent reader views.
                old = prior.data["audience"]
                old_kind = "project" if old == prior.project else "employee"
                self._current.pop((key, old_kind, old), None)
                if old != recipient and day - prior.day < prior.data["valid_workdays"]:
                    self.active_audience_replacements += 1
            self._clocks[key] = published
            self._current[key, kind, recipient] = published
            return published

        # Replacing an edition only retires the previous one for that audience.
        # An expired edition never resurrects an earlier one for the same audience.
        latest = max(
            (
                item
                for kind, recipient in (("project", project), ("employee", user))
                if (item := self._current.get((key, kind, recipient)))
                and item.project == project
                and 0 <= day - item.day < item.data["valid_workdays"]
            ),
            key=lambda item: item.entity["revision"],
            default=None,
        )
        if not latest or latest.entity != entity or latest.data != data:
            raise ValueError(
                f"Stale or missing publication or inconsistent contents at {ref}"
            )
        return latest


def _delivery(events, agenda):
    """Reconstruct the sender's delivery independently of the reviewer's context."""
    source = agenda["resources"]
    if not source:
        return None
    receipt = None
    transfer = agenda.get("transfer")
    sender = events[0]["trace"]["employee_id"]
    calls = {}
    for event in events:
        if event["action"] == "call":
            calls[event["ref"]] = event
            continue
        data = event["data"]
        if not (
            event["action"] == "result"
            and event["service"] in ("share_file", "send_mail")
            and (transfer != "findings" or event["service"] == "send_mail")
            and data.get("status") == "ok"
            and data.get("changed")
            and data.get("recipient") == agenda["contact"]
            and data.get("resource") == source[0]
            and data.get("reference")
            and data.get("operation") == event["service"]
        ):
            continue
        if (
            event["service"] == "send_mail"
            or not receipt
            or receipt["via"] != "send_mail"
        ):
            receipt = dict(
                reference=data["reference"],
                resource=data["resource"],
                revision=data["revision"],
                via=event["service"],
            )
            if transfer and event["service"] == "send_mail":
                call = calls.get(event["trace"].get("call_id"))
                if not (
                    call
                    and call["service"] == "send_mail"
                    and call["trace"]["employee_id"] == sender
                    and event["trace"]["employee_id"] == sender
                    and call["entity"]["entity_id"] == data["reference"]
                    and data.get("delivery_id") == data["reference"]
                ):
                    raise ValueError(f"Unverified mail call at {event['ref']}")
                args = call["data"]["arguments"]
                text = args.get("text")
                if not (
                    isinstance(text, str)
                    and text.strip()
                    and args.get("resource") == source[0]
                ):
                    raise ValueError(f"Missing mail contents at {event['ref']}")
                receipt["message_sha256"] = sha256(text.encode("utf-8")).hexdigest()
                if agenda.get("dependency"):
                    primary = agenda.get("primary")
                    if agenda["dependency"] == "shared_evidence":
                        receipt["source_resource"] = primary
                        primary = original_primary(agenda)
                    receipt["source_observed"] = source_observed(
                        events,
                        primary,
                        data["reference"],
                        require_revision=agenda["dependency"] == "shared_record",
                    )
    return receipt


def audit(events):
    """Process one run. A returned body or a registered description does not imply use."""
    pending, versions = {}, PublicationHistory()
    reviews, reads = Counter(), Counter()
    transfers, dependencies = Counter(), Counter()
    n = publications = 0
    last_clock = (-1, "")
    for trace, rows in groupby(events, lambda e: e["trace"]["trace_id"]):
        batch = list(rows)
        first = batch[0]
        if first["action"] != "activity":
            raise ValueError(f"Missing activity at {trace}")
        n += 1
        user = first["trace"]["employee_id"]
        day = int(trace[1:].split("T")[0])
        if (day, first["time"]) < last_clock:
            raise ValueError(f"Out-of-order activity at {trace}")
        last_clock = day, first["time"]
        agenda = first["data"].get("agenda", {})
        handoff = agenda.get("handoff")
        transfer = agenda.get("transfer")
        basis = agenda.get("dependency")
        if transfer not in (None, "findings", "document"):
            raise ValueError(f"Unknown handoff type at {trace}")
        if basis is not None and (
            basis not in DEPENDENCIES
            or transfer != "findings"
            or not handoff
            or agenda.get("side") not in ("send", "review")
        ):
            raise ValueError(f"Invalid dependency at {trace}")
        if agenda.get("side") == "send":
            if handoff in pending:
                raise ValueError(f"Duplicate handoff at {trace}")
            primary = agenda.get("primary")
            if (
                basis
                and primary
                and (
                    primary not in agenda["resources"]
                    or (basis == "shared_record" and primary != agenda["resources"][0])
                )
            ):
                raise ValueError(f"Invalid dependency source at {trace}")
            pending[handoff] = (
                user,
                agenda["contact"],
                transfer,
                basis,
                _delivery(batch, agenda),
            )
        if agenda.get("side") == "review":
            prior = pending.pop(handoff, None)
            receipt = agenda.get("delivery")
            if prior != (agenda["contact"], user, transfer, basis, receipt):
                raise ValueError(f"Unverified sender or receipt at {trace}")
            if basis:
                if receipt and type(receipt.get("source_observed")) is not bool:
                    raise ValueError(f"Invalid source observation at {trace}")
                stage = dependency_evidence(batch)
                dependencies["required"] += 1
                dependencies[basis] += 1
                dependencies[stage["status"]] += 1
            evidence = review_evidence(batch)
            reviews[evidence["status"]] += 1
            if transfer:
                transfers[f"{transfer}_required"] += 1
                transfers[f"{transfer}_verified"] += evidence["transfer_verified"]
                if evidence["via"] == "send_mail":
                    transfers["message_verified"] += evidence["message_verified"]
                    transfers["attachment_returned"] += evidence["attachment_returned"]
        for row in batch:
            if row["action"] not in ("publish", "read"):
                continue
            edition = versions.observe(row, first, day)
            if row["action"] == "publish":
                publications += 1
            elif edition and edition.writer is not None and edition.writer != user:
                reads[row["service"]] += 1
    if pending:
        raise ValueError("Incomplete handoff pairs")
    return dict(
        activities=n,
        handoffs=reviews.total(),
        reviews=reviews,
        **({"transfers": transfers} if transfers else {}),
        **({"dependencies": dependencies} if dependencies else {}),
        publications=publications,
        active_audience_replacements=versions.active_audience_replacements,
        cross_employee_reads=reads,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    args = parser.parse_args()
    manifest = json.loads((args.run / "manifest.json").read_text())
    if manifest["recording"] != "full" or manifest["status"] != "completed":
        parser.error("Expected a complete full run")
    with (args.run / "public/events.jsonl").open() as stream:
        summary = audit(map(json.loads, stream))
    planned = manifest.get("planning", {})
    dependencies = summary.get("dependencies", {})
    if (
        summary["activities"] != manifest["activities"]
        or summary["handoffs"] != planned.get("handoffs", 0)
        or dependencies.get("required", 0) != planned.get("dependencies", 0)
        or any(
            dependencies.get(basis, 0) != planned.get(f"{basis}_dependencies", 0)
            for basis in DEPENDENCIES
        )
    ):
        raise ValueError("Incomplete public log")
    print(
        json.dumps(
            dict(run=manifest["run_id"], version=manifest["work_context"], **summary),
            indent=2,
        )
    )
