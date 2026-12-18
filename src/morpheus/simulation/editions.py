"""Run-scoped, immutable editions of enterprise resources.

An edition belongs to a scheduled edit, including routine edits. Parallel
employee workers consume a frozen plan. No version is inferred from an outcome.
"""

from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from morpheus.domain.calendar import date_key, clock


@dataclass(frozen=True)
class Edition:
    resource: str
    revision: int
    field: str
    value: Any
    starts: tuple
    owner: str
    slot: int

    def expose(self, record, context, employee):
        """Publish the exact revision that supplied a field, never an author label."""
        if record.get("source_id", record.get("document_id")) != self.resource:
            raise ValueError("edition resource mismatch")
        when = (*date_key((context["week"], context["date"])), clock(context["scheduled_time"]))
        if when < self.starts or (
            when == self.starts and (employee != self.owner or context["schedule_index"] <= self.slot)
        ):
            raise ValueError("read precedes the scheduled edit")
        observed = {**record.get("facts", {}), **record.get("filing_rule", {})}
        if (self.field not in observed or type(observed[self.field]) is not type(self.value)
                or observed[self.field] != self.value):
            raise ValueError("field value differs from the selected edition")
        record["revision"] = self.revision


def allocate(writes):
    """Allocate once in business-time order, independently of thread or input order."""
    latest = defaultdict(int)
    seen = set()
    for w in sorted(
        writes,
        key=lambda w: (
            *date_key((w["week"], w["date"])),
            clock(w["sim_time"] or "") or 0,
            w["author_id"],
            w["schedule_index"] or 0,
        ),
    ):
        if w.get("trace_id") and w["trace_id"] in seen:
            raise ValueError("duplicate edit slot")
        seen.add(w.get("trace_id"))
        editions = {}
        for target in w["targets"]:
            resource = target["id"]
            if resource in editions:
                raise ValueError("duplicate resource in one edit")
            # The proposed revision already accounts for the seed catalog revision.
            revision = max(latest[resource] + 1, int(target["revision"] or 2))
            latest[resource] = target["revision"] = revision
            value = deepcopy(w["value"])
            editions[resource] = Edition(
                resource,
                revision,
                w["field"],
                value,
                (*date_key((w["week"], w["date"])), clock(w["sim_time"] or "") or 0),
                w["author_id"],
                w["schedule_index"] or 0,
            )
        w["_editions"] = editions


def expose(write, resource, context, employee):
    if not write or "_editions" not in write:
        return
    key = resource.get("source_id", resource.get("document_id"))
    edition = write["_editions"].get(key)
    if edition is None:
        raise ValueError(f"no issued edition for {key}")
    if section := write.get("_section"):
        actual = resource.get(section, {}).get(edition.field)
        if type(actual) is not type(edition.value) or actual != edition.value:
            raise ValueError("observed data differs from the published field path")
    edition.expose(resource, context, employee)
