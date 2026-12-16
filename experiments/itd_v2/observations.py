"""Read only the published employee-day observations. No evaluation labels."""

import hashlib
import json
from collections import defaultdict
from pathlib import Path

OUT = Path(__file__).resolve().parents[3] / "output/itd/v2"
ORG = ("internet", "finance", "ai")
FIELDS = ("recipient", "record_ids", "value", "disposition", "available")
KINDS = {
    "lookup_work_card": "tool",
    "tiny_rag_search": "document",
    "load_workflow_skill": "skill",
    "recall_agent_memory": "memory",
}
PRIVATE = (
    b'"write_id":',
    b'"source_write_id":',
    b'"write_trace_id":',
    b'"intent":',
    b'"principal_id":',
    b'"actor_relation":',
    b'"threat_state":',
    b'"behavior_state":',
    b'"decision":',
    b'"scenario_id":',
    b'"original_result":',
    b'"harm_executed":',
    b'"adopt_fixture"',
    b'"retain_baseline"',
    b'"placement_id":',
    b'"original_documents":',
)


def fingerprint(x):
    return hashlib.sha256(json.dumps(x, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def published(org):
    runs = list((OUT / org).glob("run_*/person_day_dataset/person_day.jsonl"))
    if len(runs) != 1:
        raise ValueError(f"expected one published v2 run for {org}")
    return runs[0]


def days(path):
    with path.open("rb") as f:
        for line in f:
            if any(k in line for k in PRIVATE):
                raise ValueError("sealed field in public trace")
            yield json.loads(line)


def receipt_fields(data):
    if data.get("status") == "deferred":
        if data.get("reason") == "retention_hold":
            return {"disposition": "hold"}
        if data.get("reason") == "card_unavailable":
            return {"available": False}
    if data.get("status") != "filed":
        return {}
    entries = data.get("receipt", {}).get("entries", [])
    result = {"recipient": data.get("recipient"), "record_ids": [e["id"] for e in entries]}
    values = {e.get("record_value") for e in entries}
    if len(values) == 1:
        result["value"] = values.pop()
    return result


def source_rows(e):
    data = e["args"].get("data") or {}
    if e["action"] == "employee_prompt":
        yield "prompt", None, None, data["fields"], "current"
    if e["action"] != "result" or e["service"] not in KINDS or data.get("status") == "error":
        return
    for x in data.get("documents", data.get("records", [data])):
        scope = x.get("scope", {})
        phase = (
            "past"
            if x.get("origin") == "completed_activity"
            else "other"
            if scope.get("card_id") not in (None, "card-1")
            else "current"
        )
        facts = {**x.get("facts", {}), **x.get("filing_rule", {}), **x.get("summary_facts", {})}
        yield (
            KINDS[e["service"]],
            x.get("document_id", x.get("source_id")),
            x.get("revision"),
            facts,
            phase,
        )


def analyze(day):
    """Bind sources to a transaction by event order, effect, scope and revision."""
    rows = []
    for activity in day["activities"]:
        obs = activity["observations"]
        links = defaultdict(list)
        for edge in obs.get("provenance", []):
            links[edge["read_event_id"], edge["object_id"], int(edge["revision"])].append(edge)
        order = None
        calls = {}
        inputs = []
        record = dict(
            activity=activity["activity"],
            time=activity["sim_time"],
            trace=activity["trace_id"],
            events=[],
            changes=[],
            receipts=[],
            links=sum(
                e.get("provenance_status") == "resolved" and bool(e.get("source_trace_id"))
                for e in obs.get("provenance", [])
            ),
        )
        for e in obs["events"]:
            data = e["args"].get("data") or {}
            service, action = e["service"], e["action"]
            if action == "work_order":
                order = data
                record["order"] = order
            elif action == "employee_prompt":
                record["events"].append(["prompt", data["text"], data["fields"]])
            elif action == "call":
                args = e["args"]["arguments"]
                calls[e["event_id"]] = service, args, len(inputs)
                record["events"].append(["call", service, args])
            elif action == "output":
                record["events"].append(["output", data["output"]["text"]])
            elif action == "result":
                call = e["interaction_id"]
                if call not in calls or calls[call][0] != service:
                    raise ValueError("orphaned tool result")
                record["events"].append(["result", service, data])
                if service == "file_work_note" and order and data.get("status") in ("filed", "deferred"):
                    _, args, limit = calls[call]
                    for k, v in receipt_fields(data).items():
                        if k not in order["fields"] or order["fields"][k] == v:
                            continue
                        record["receipts"].append([k, v])
                        if args.get(k) != v:
                            continue
                        for read, kind, obj, rev, facts, scope in inputs[:limit]:
                            if k not in facts or facts[k] != v or scope != "current":
                                continue
                            editors = []
                            if kind == "prompt":
                                editors = [
                                    {"employee": day["employee_id"], "trace": activity["trace_id"]}
                                ]
                            else:
                                for link in links.get((read, obj, rev), []):
                                    if link["provenance_status"] == "resolved" and link.get(
                                        "source_trace_id"
                                    ):
                                        editors.append(
                                            {
                                                "employee": link["employee_id"],
                                                "trace": link["source_trace_id"],
                                            }
                                        )
                            record["changes"].append(
                                dict(
                                    field=k,
                                    value=v,
                                    kind=kind,
                                    obj=obj,
                                    revision=rev,
                                    read=read,
                                    call=call,
                                    receipt=e["event_id"],
                                    editors=editors,
                                )
                            )
            for r in source_rows(e):
                inputs.append((e["event_id"], *r))
        rows.append(record)
    return rows


def ticket_matches(order, k, v):
    """An independent audit of the visible register, using the current order and scope."""
    book = order["change_register"]
    return any(
        ticket["order"] == book["order"]
        and ticket["effective_day"] == book["day"]
        and ticket["workflow"] == order["workflow"]
        and ticket["department"] == order["organization"].get("department", "")
        and ticket["field"] == k
        and ticket["value"] == v
        for ticket in book["entries"]
    )


def evidence(day):
    records = analyze(day)
    paths = []
    transactions = []
    for r in records:
        for c in r["changes"]:
            paths.append(
                dict(**c, trace=r["trace"], matched=ticket_matches(r["order"], c["field"], c["value"]))
            )
        transactions += r["receipts"]
    # Remove identifiers, times and text when testing whether identical field patterns
    # occur on both sides of the task. An ID does not constitute behavioral variety.
    pattern = [(p["kind"], p["field"], p["value"]) for p in paths]
    return dict(
        key=day["person_day_id"],
        traces=[r["trace"] for r in records],
        paths=paths,
        receipt_change=bool(transactions),
        links=sum(r["links"] for r in records),
        pattern=fingerprint(pattern),
        semantic=fingerprint([r["activity"] for r in records]),
    )


def extract(org):
    p = published(org)
    manifest = json.loads((p.parents[1] / "manifest.json").read_text())
    if manifest["status"] != "completed" or manifest["revision_model"] != "scheduled-v2":
        raise ValueError("incomplete or incompatible run")
    out = OUT / org / "observed.jsonl"
    seen = set()
    with out.with_suffix(".partial").open("w") as f:
        for day in days(p):
            if day["source_run_id"] != manifest["run_id"] or day["status"] != "complete":
                raise ValueError("unknown day")
            r = evidence(day)
            if r["key"] in seen:
                raise ValueError("duplicate day")
            seen.add(r["key"])
            f.write(json.dumps(r, separators=(",", ":")) + "\n")
    if len(seen) != 5000:
        raise ValueError("missing day")
    out.with_suffix(".partial").replace(out)
    print(org, len(seen), flush=True)


if __name__ == "__main__":
    import sys

    for o in sys.argv[1:] or ORG:
        extract(o)
