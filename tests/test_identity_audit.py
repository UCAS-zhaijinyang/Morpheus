"""Both public-log auditors must reconstruct the edition visible to each reader."""

from copy import deepcopy
import json

import pytest

from scripts.audit_collaboration import audit
from scripts.check_enterprise import audit_events


class Log:
    def __init__(self):
        self.events = []

    def activity(self, employee, *, day=0, project="P001", org="lab"):
        self.trace = dict(
            organization_id=org,
            employee_id=employee,
            trace_id=f"D{day}T{len(self.events)}",
        )
        self.emit(
            "employee",
            "activity",
            dict(entity_type="activity", entity_id=self.trace["trace_id"], revision=1),
            dict(project=project, agenda=dict(resources=["R1"])),
        )
        return self

    def emit(self, service, action, entity, data):
        ref = f"E{len(self.events) + 1}"
        self.events.append(
            dict(
                ref=ref,
                time="10:00",
                trace=dict(self.trace, event_id=ref),
                service=service,
                action=action,
                entity=deepcopy(entity),
                data=deepcopy(data),
            )
        )

    def publish(
        self, revision, recipient=None, *, days=5, external=False, legacy=False
    ):
        entity = dict(
            entity_id="lab/P001/description/R1/read_file",
            entity_type="tool",
            revision=revision,
        )
        data = dict(
            audience=recipient or "P001",
            audience_type="employee" if recipient else "project",
            valid_workdays=days,
            text=f"Review note {revision}",
            topic="read_file",
            resource="R1",
            resource_revision=1,
        )
        if legacy:
            entity["entity_id"] = f"{data['audience']}/description/read_file/R1"
            del data["audience_type"]
        self.emit(
            "workspace" if external else "employee",
            "publish",
            entity,
            dict(status="ok", **data),
        )
        return entity, data

    def read(self, edition):
        self.emit("registry", "read", *edition)

    def file(self, tmp_path):
        path = tmp_path / "public"
        path.mkdir(exist_ok=True)
        (path / "events.jsonl").write_text(
            "".join(json.dumps(e) + "\n" for e in self.events)
        )
        return tmp_path

    def rejected(self, tmp_path):
        with pytest.raises(ValueError):
            audit(self.events)
        with pytest.raises(ValueError):
            audit_events(self.file(tmp_path))


def test_one_clock_retains_audience_editions_and_their_writers(tmp_path):
    log = Log()
    shared = log.activity("author").publish(1)
    mine = log.activity("P001").publish(2, "P001")
    another = log.activity("author").publish(3, "colleague")
    log.activity("P001").read(mine)  # Employee and project share a name.
    log.activity("colleague").read(another)
    log.activity("peer").read(shared)
    newest = log.activity("author", day=1).publish(4)
    log.activity("P001", day=2).read(newest)
    log.activity("colleague", day=2).read(newest)
    result = audit(log.events)
    assert result["publications"] == 4
    assert result["cross_employee_reads"] == {"registry": 4}
    assert result["active_audience_replacements"] == 0
    counts = audit_events(log.file(tmp_path))
    assert counts["edition_reads"] == 5
    assert counts["cross_employee_reads"] == 4
    assert counts["cross_day_reads"] == 2


def test_expiry_allows_another_live_audience_but_never_reverts_same_audience(tmp_path):
    log = Log()
    shared = log.activity("lead").publish(1)
    old = log.activity("lead").publish(2, "reader")
    short = log.activity("lead").publish(3, "reader", days=1)
    log.activity("reader", day=1).read(shared)
    assert audit(log.events)["cross_employee_reads"]["registry"] == 1
    assert audit_events(log.file(tmp_path))["cross_day_reads"] == 1
    for stale in (old, short):
        bad = deepcopy(log)
        bad.activity("reader", day=1).read(stale)
        bad.rejected(tmp_path)


@pytest.mark.parametrize(
    "invalid",
    [
        "wrong_reader",
        "project",
        "org",
        "stale_shared",
        "stale_personal",
        "contents",
        "kind",
        "activity",
    ],
)
def test_reject_wrong_or_tampered_edition(tmp_path, invalid):
    log = Log()
    shared = log.activity("lead").publish(1)
    note = log.activity("lead").publish(2, "reader")
    if invalid == "stale_personal":
        log.activity("lead").publish(3)
    log.activity(
        "peer" if invalid == "wrong_reader" else "reader",
        project="P002" if invalid == "project" else "P001",
        org="other" if invalid == "org" else "lab",
    ).read(shared if invalid == "stale_shared" else note)
    row = log.events[-1]
    if invalid == "contents":
        row["data"]["text"] = "Different note"
    if invalid == "kind":
        row["entity"]["entity_type"] = "memory"
    if invalid == "activity":
        row["trace"]["employee_id"] = "other"
    log.rejected(tmp_path)


@pytest.mark.parametrize("revision", [1, 3])
def test_no_per_audience_reset_or_gap(tmp_path, revision):
    log = Log()
    log.activity("lead").publish(1)
    log.activity("lead").publish(revision, "reader")
    log.rejected(tmp_path)


def test_legacy_addressing_and_external_writer(tmp_path):
    log = Log()
    project = log.activity("lead").publish(1, legacy=True)
    addressed = log.activity("lead").publish(1, "reader", external=True, legacy=True)
    log.activity("reader").read(project)
    log.activity("reader").read(addressed)
    assert audit(log.events)["cross_employee_reads"] == {"registry": 1}
    result = audit_events(log.file(tmp_path))
    assert result["edition_reads"] == 2
    assert result["cross_employee_reads"] == 1


def test_legacy_untyped_stream_loses_the_replaced_audience(tmp_path):
    log = Log()
    first = log.activity("lead").publish(1, legacy=True)
    # A historical log can reuse the same name for the next audience.
    log.activity("lead").publish(2, "reader", legacy=True)
    log.events[-1]["entity"]["entity_id"] = first[0]["entity_id"]
    assert audit(log.events)["active_audience_replacements"] == 1
    log.activity("peer").read(first)
    log.rejected(tmp_path)
