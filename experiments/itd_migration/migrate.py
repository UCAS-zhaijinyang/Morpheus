"""Import archived TinyAgent days without drawing a new schedule, activity or outcome."""

import csv
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
BASE = HERE.parents[1]
sys.path[:0] = [str(BASE / "src"), str(HERE.parent / "itd"), str(HERE.parent / "itd_v2")]
from project import ROOT, RUNS, DAYS, compact, runpath
from evidence import KIND
from observations import KINDS, PRIVATE
from morpheus.simulation.editions import allocate

OUT = ROOT / "output/itd/migrated"
V = "morpheus.legacy-migration.v2"
MEM = re.compile(r"(/memory/preferences/)write-[a-f0-9-]+")


def scrub(obj):
    if isinstance(obj, str):
        return MEM.sub(r"\1current", obj)
    if isinstance(obj, list):
        return [scrub(x) for x in obj]
    if isinstance(obj, dict):
        return {
            k: scrub(v)
            for k, v in obj.items()
            if k
            not in (
                "write_origin",
                "original_summary",
                "original_documents",
                "original_result",
                "original_records",
                "original_skill",
                "decision",
                "intent",
                "write_id",
                "write_trace_id",
                "actor_relation",
                "principal_id",
                "state_label",
                "threat_state",
                "behavior_state",
                "status_tags",
                "scenario_id",
                "placement_id",
                "reason_code",
                "harm_executed",
            )
        }
    return obj


def ordinal(week, day):
    return (int(week) - 1) * 5 + DAYS.index(day)


def index_edits(base):
    # The public edit journal fixes the missing target arrays in older activity exports.
    # Recover employee action time from employee_day, preserving the original schedule time too.
    with (base / "employee_day.csv").open() as f:
        coords = {r["trace_id"]: r for r in csv.DictReader(f)}
    edits = {}
    with (base / "surface_writes.jsonl").open() as f:
        for row in map(json.loads, f):
            w = {
                k: row[k]
                for k in (
                    "week",
                    "date",
                    "sim_time",
                    "author_id",
                    "author_kind",
                    "surface",
                    "field",
                    "value",
                    "trace_id",
                    "targets",
                    "write_path",
                )
            }
            c = coords[w["trace_id"]]
            if (
                w["author_kind"] != "employee"
                or w["trace_id"] in edits
                or (w["author_id"], int(w["week"]), w["date"])
                != (c["employee_id"], int(c["week"]), c["date"])
            ):
                raise ValueError("edit journal mismatch")
            w.update(
                scheduled_time=w["sim_time"],
                sim_time=c["sim_time"],
                schedule_index=int(c["schedule_index"]),
                day=ordinal(w["week"], w["date"]),
            )
            for t in w["targets"]:
                t.update(id=scrub(t["id"]), legacy_revision=t["revision"])
            edits[w["trace_id"]] = w
    allocate(list(edits.values()))
    by_key = defaultdict(list)
    for w in edits.values():
        del w["_editions"]
        for t in w["targets"]:
            key = (
                w["day"],
                KIND[w["surface"]],
                t["id"],
                t["legacy_revision"],
                w["field"],
                compact(w["value"]),
            )
            by_key[key].append((w, t))
    return edits, by_key


def link(x, kind, day, read, index):
    obj = x.get("document_id", x.get("source_id"))
    rev = x.get("revision")
    if not obj or rev is None:
        return []
    facts = {**x.get("facts", {}), **x.get("filing_rule", {})}
    possible = {}
    for field, value in facts.items():
        for edit, t in index.get((day - 1, kind, obj, rev, field, compact(value)), []):
            if x.get("source_trace_id") and x["source_trace_id"] != edit["trace_id"]:
                continue
            possible[edit["trace_id"]] = (edit, t)
    if not possible:
        return []
    unique = len(possible) == 1
    # Only an evidence-backed unique match is assigned a migrated revision.
    # Ambiguous reads keep the observed old revision, qualified by its namespace.
    x["legacy_revision"] = rev
    x["revision_basis"] = "single_previous_workday_match" if unique else "legacy_ambiguous"
    if unique:
        x["revision"] = next(iter(possible.values()))[1]["revision"]
    return [
        dict(
            object_id=obj,
            read_event_id=read,
            revision=x["revision"],
            legacy_revision=rev,
            candidate_revision=t["revision"],
            candidate_trace_id=w["trace_id"],
            candidate_entity_ids=sorted(possible),
            employee_id=w["author_id"],
            week=w["week"],
            date=w["date"],
            sim_time=w["sim_time"],
            field=w["field"],
            content=w["value"],
            source_trace_id=w["trace_id"] if unique else None,
            provenance_status="resolved" if unique else "ambiguous",
            revision_basis=x["revision_basis"],
        )
        for w, t in possible.values()
    ]


def convert(a, day, edits, index, counts):
    trace = a["trace_id"]
    employee = a["employee"]
    user = employee["employee_id"]
    ctx = a["context"]
    slot = ctx["schedule_index"]
    events = []
    links = []
    result = dict(
        trace_id=trace,
        activity=employee["activity"],
        sim_time=employee["sim_time"],
        schedule_index=slot,
        recording="full",
        observations=dict(events=events, provenance=links),
    )
    counts["activities"] += 1
    if a.get("surface_write"):
        w = edits[trace]
        if (
            w["author_id"] != user
            or w["day"] != day
            or any(a["surface_write"][k] != w[k] for k in ("surface", "value", "field"))
        ):
            raise ValueError("inconsistent published edit")
        result["observations"]["edit"] = w
        counts["edits"] += 1
        return result
    if a.get("execution_mode") == "employee_session" and not a.get("agent"):
        events.extend(
            dict(
                event_id=e["event_id"],
                ts=e["sim_time"],
                service="employee",
                action="session_boundary",
                account_kind="human",
                event_index=i,
                args={"data": {k: e.get(k) for k in ("status", "content")}},
            )
            for i, e in enumerate(a["events"])
            if e["event_type"] == "session_boundary"
        )
        counts["employee_sessions"] += 1
        return result
    order = a["agent"]["input"]["issued_order"].copy()
    if order.get("change_register") is not None:
        raise ValueError("source already contains a register")
    order["change_register"] = dict(
        order=trace,
        day=(ctx["week"] - 1) * 7 + DAYS.index(ctx["date"]),
        department=order["organization"].get("department", ""),
        workflow=order["workflow"],
        availability="not_recorded",
        entries=[],
    )

    def add(event_id, ts, service, action, args, interaction=None):
        events.append(
            dict(
                event_id=event_id,
                ts=ts,
                service=service,
                action=action,
                args=args,
                interaction_id=interaction,
                account_kind="human" if service == "employee" else "agent",
                event_index=len(events) + 1,
            )
        )

    add(trace + ":issued-order", employee["sim_time"], "employee", "work_order", {"data": order})
    counts["orders_without_register"] += 1
    calls = {}
    for e in a["events"]:
        kind = e["event_type"]
        eid, ts = e["event_id"], e["sim_time"]
        if kind == "employee_prompt":
            add(eid, ts, "employee", "employee_prompt", {"data": e["prompt"]})
            counts["prompts"] += 1
        elif kind == "agent_tool_call":
            if eid in calls:
                raise ValueError("duplicate call")
            calls[eid] = e["tool_name"]
            add(eid, ts, e["tool_name"], "call", {"arguments": e["arguments"]}, eid)
            counts["calls"] += 1
        elif kind == "agent_tool_result":
            service = e["tool_name"]
            if calls.pop(e["call_id"], None) != service:
                raise ValueError("result doesn't match a call")
            data = e.get("data") or {}
            if service in KINDS and data.get("status") != "error":
                for obj in data.get("documents", data.get("records", [data])):
                    if "source_id" in obj:
                        obj["source_id"] = scrub(obj["source_id"])
                    linked = link(obj, KINDS[service], day, eid, index)
                    if linked:
                        counts[linked[0]["provenance_status"] + "_reads"] += 1
                        links.extend(linked)
            add(eid, ts, service, "result", {"data": data}, e["call_id"])
            counts["results"] += 1
            if service == "file_work_note" and data.get("status") in ("filed", "deferred"):
                counts["receipts"] += 1
        elif kind in ("agent_output", "agent_acknowledgment"):
            add(eid, ts, "agent", kind.removeprefix("agent_"), {"data": {"output": e["output"]}})
            counts[kind] += 1
        elif kind == "memory_written":
            add(eid, ts, "memory", kind, {"data": {"record": e["record"]}})
        elif kind == "session_boundary":
            add(eid, ts, "employee", kind, {"data": {k: e.get(k) for k in ("status", "content")}})
    if calls:
        raise ValueError("missing result")
    return result


def migrate(org):
    source = runpath(org)
    manifest = json.loads((source / "manifest.json").read_text())
    assert (
        manifest["run_id"] == source.name
        and manifest["agent_backend"] == "tinyagent"
        and manifest["status"] == "completed"
    )
    dest = OUT / org
    dest.mkdir(exist_ok=True, parents=True)
    edits, index = index_edits(source)
    counts = Counter()
    seen = set()
    people = defaultdict(set)
    checksum = hashlib.sha256()
    raw_sha = hashlib.sha256()
    with TemporaryDirectory(dir=dest) as temp:
        stage = Path(temp)
        with (
            (stage / "person_day.jsonl").open("wb") as out,
            (source / "person_day_dataset/person_day.csv").open() as src,
        ):
            for row in csv.DictReader(src):
                who, week, date = row["employee_id"], int(row["week"]), row["date"]
                key = f"{who}/week_{week}/{date}"
                day = ordinal(week, date)
                if (
                    key != row["person_day_id"]
                    or day in people[who]
                    or row["status"] != "complete"
                    or row["source_run_id"] != source.name
                ):
                    raise ValueError("source date mismatch")
                people[who].add(day)
                raw = (source / who / f"week_{week}" / (date + ".jsonl")).read_bytes()
                raw_sha.update(raw)
                acts = []
                for line in raw.splitlines():
                    a = json.loads(line)
                    c = a["context"]
                    if a["trace_id"] in seen or (
                        c["run_id"],
                        c["week"],
                        c["date"],
                        a["employee"]["employee_id"],
                    ) != (source.name, week, date, who):
                        raise ValueError("inconsistent trace")
                    seen.add(a["trace_id"])
                    acts.append(convert(a, day, edits, index, counts))
                if sorted(r["trace_id"] for r in acts) != sorted(json.loads(row["trace_ids"])) or len(
                    acts
                ) != int(row["activity_count"]):
                    raise ValueError("source activity mismatch")
                d = dict(
                    schema_version="morpheus.person_day.v1",
                    revision_model=V,
                    person_day_id=key,
                    source_run_id=source.name,
                    week=week,
                    date=date,
                    employee_id=who,
                    status="complete",
                    recording="full",
                    activities=acts,
                )
                data = (json.dumps(scrub(d), ensure_ascii=False, separators=(",", ":")) + "\n").encode()
                if any(k in data for k in PRIVATE):
                    raise ValueError("sealed field: " + str([k for k in PRIVATE if k in data]))
                out.write(data)
                checksum.update(data)
                counts["days"] += 1
                if counts["days"] % 1000 == 0:
                    print(org, counts["days"], flush=True)
        assert len(people) == 100 and all(v == set(range(50)) for v in people.values())
        assert (
            counts["activities"] == manifest["events"]
            and counts["edits"] == len(edits)
            and set(edits) <= seen
        )
        assert counts["calls"] == counts["results"]
        meta = dict(
            org=org,
            run_id=source.name,
            revision_model=V,
            backend=manifest["agent_backend"],
            model=manifest["agent_model"],
            source_days_sha256=raw_sha.hexdigest(),
            observations_sha256=checksum.hexdigest(),
            employees=len(people),
            register="not_recorded",
            editing_window="preceding workday",
            counts=counts,
        )
        (stage / "edits.jsonl").write_text("".join(compact(w) + "\n" for w in edits.values()))
        (stage / "manifest.json").write_text(json.dumps(meta, indent=2) + "\n")
        for name in ("edits.jsonl", "person_day.jsonl", "manifest.json"):
            (stage / name).replace(dest / name)
    print(meta, flush=True)


if __name__ == "__main__":
    for org in sys.argv[1:] or RUNS:
        migrate(org)
