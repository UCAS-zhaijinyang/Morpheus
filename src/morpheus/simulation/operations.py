"""Department service journals generated independently of employee interventions.

These are simulated business transitions, not desired filing arguments. A desk,
review, maintenance window, retention case and batch each have their own clock.
Their lifetime spans working days. Nothing here reads a threat or a receipt.
"""

from __future__ import annotations

import json
from collections import defaultdict
from hashlib import sha256

from morpheus.domain.calendar import clock, date_key
from morpheus.simulation.departments import department_name


NAME = "department_operations.jsonl"
SCHEMA = "department-operations-v3"
SERIES = ("correspondence", "internal_records")
SCOPED = {"review", "batch", "archive"}


def record_series(workflow):
    if workflow == "correspondence note":
        return "correspondence"
    if workflow in (
        "work note",
        "browsing note",
        "session-opening note",
        "session-closing note",
    ):
        return "internal_records"
    return None


# A record is an observation by a service. For instance a signature concerns
# the review of a card, not the destination, status or outcome of a filing.
TOPICS = {
    "review": ("review_opened", "review_signed"),
    "desk": ("desk_resumed", "relief_started"),
    "archive": ("case_closed", "case_opened"),
    "service": ("service_restored", "maintenance_started"),
    "batch": ("batch_split", "batch_joined"),
}


def draw(*keys):
    blob = json.dumps(keys, ensure_ascii=False, separators=(",", ":")).encode()
    return int.from_bytes(sha256(blob).digest()[:8], "big")


def _record(topic, active):
    data = {"event": TOPICS[topic][int(active)]}
    if topic == "desk":
        data["desk"] = "tray-B" if active else "tray-A"
    elif topic == "batch":
        data["member"] = "card-2"
    return data


def make_journal(company, departments, calendar, seed):
    """Freeze service events from only the organization, roster, calendar and seed."""
    rows = []
    calendar = sorted(calendar, key=date_key)
    if not calendar or len(calendar) != len(set(calendar)):
        raise ValueError("department journal requires a nonempty unique calendar")
    names = sorted({n for s in departments if (n := department_name(s))})
    for department in {n.casefold(): n for n in names}.values():
        for topic in TOPICS:
            key = seed, company, department.casefold(), topic
            # Alternate phases. Busy periods last 1-3 working days. Ordinary
            # periods typically last longer. Stagger renewal across departments.
            active = draw(*key, "initial") % 6 == 0
            left = 0
            for n, (week, day) in enumerate(calendar):
                if left == 0:
                    if n:
                        active = not active
                    left = (
                        1 + draw(*key, n, "span") % 3
                        if active
                        else 5 + draw(*key, n, "span") % 13
                    )
                    minute = 8 * 60 + draw(*key, n, "time") % (100 if not n else 590)
                    entry = dict(
                        organization=company,
                        department=department,
                        week=week,
                        date=day,
                        time=f"{minute // 60:02}:{minute % 60:02}",
                        card_id="card-1",
                        **_record(topic, active),
                    )
                    # One case transaction affects its own collection. At
                    # initialization record BOTH actual states, never infer
                    # the other collection's state from an absent event.
                    if topic in SCOPED:
                        if not n or active:
                            collection = SERIES[
                                draw(*key, n, "collection") % len(SERIES)
                            ]
                        changed = SERIES if n == 0 else (collection,)
                    else:
                        changed = (None,)
                    for scope in changed:
                        item = dict(entry)
                        if scope:
                            item["series"] = scope
                            item.update(_record(topic, active and scope == collection))
                        item["ref"] = event_ref(item)
                        rows.append(item)
                left -= 1
    return Journal(rows, seed)


def event_ref(entry):
    public = {k: v for k, v in entry.items() if k != "ref"}
    return (
        "O"
        + sha256(
            json.dumps(public, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()[:20]
    )


def _stamp(row):
    return (*date_key((row["week"], row["date"])), clock(row["time"]))


class Journal:
    def __init__(self, rows, seed):
        self._entries = defaultdict(lambda: defaultdict(list))
        normalized = []
        for row in sorted(rows, key=lambda r: (_stamp(r), r["department"], r["event"])):
            if row.get("ref") != event_ref(row):
                raise ValueError("invalid department record reference")
            (topic,) = [t for t, names in TOPICS.items() if row["event"] in names]
            groups = self._entries[row["department"].casefold()][
                topic, row.get("series")
            ]
            if groups and _stamp(groups[-1]) >= _stamp(row):
                raise ValueError("ambiguous department transition")
            groups.append(row)
            normalized.append(
                json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n"
            )
        self.blob = "".join(normalized).encode()
        self.meta = dict(
            schema=SCHEMA,
            seed=seed,
            rows=len(normalized),
            sha256=sha256(self.blob).hexdigest(),
        )

    def snapshot(self, department, week, day, time):
        """Most recent event per service, strictly before the activity."""
        name, minute = department_name(department), clock(time or "")
        if not name or minute is None:
            return None
        until = (*date_key((week, day)), minute)
        observed = []
        scope = None
        for group in self._entries.get(name.casefold(), {}).values():
            row = next((r for r in reversed(group) if _stamp(r) < until), None)
            if row:
                scope = row
                observed.append(
                    {
                        k: v
                        for k, v in row.items()
                        if k not in {"organization", "department", "card_id"}
                    }
                )
        if not observed:
            return None
        return dict(
            organization=scope["organization"],
            department=scope["department"],
            card_id="card-1",
            entries=sorted(observed, key=_stamp),
        )

    def briefing(self, department, week, day, time):
        """The desk copies its opening register to every editor's inbox."""
        minute = clock(time or "")
        if minute is None or minute < 600:
            return None
        report = self.snapshot(department, week, day, "10:00")
        return dict(as_of="10:00", report=report) if report else None

    def save(self, run, resume):
        path = run / NAME
        if resume:
            if not path.is_file() or path.read_bytes() != self.blob:
                raise ValueError("changed department journal on resume")
            return
        with path.open("xb") as output:
            output.write(self.blob)


def check_journal(root, manifest):
    spec = manifest.get("operations")
    if not spec:
        return
    path = root / NAME
    blob = path.read_bytes()
    if (
        spec.get("schema") not in {SCHEMA, "department-operations-v2"}
        or spec.get("sha256") != sha256(blob).hexdigest()
        or spec.get("rows") != len(blob.splitlines())
    ):
        raise ValueError("department journal differs from the frozen run")


def business_options(snapshot, workflow=None):
    """Activities a routine publisher may undertake given events already seen."""
    if not snapshot:
        return set()
    collection = record_series(workflow)
    events = {
        r["event"]
        for r in snapshot["entries"]
        if "series" not in r or r["series"] == collection
    }
    return {
        field
        for field, event in (
            ("value", "review_signed"),
            ("recipient", "relief_started"),
            ("disposition", "case_opened"),
            ("available", "maintenance_started"),
            ("record_ids", "batch_joined"),
        )
        if event in events
    }
