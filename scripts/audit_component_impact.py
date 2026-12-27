"""Check recorded policy outcomes separately from paired integrity experiments."""

# ruff: noqa: E402
import argparse
from collections import Counter, defaultdict
import csv
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from morpheus.enterprise.batch import publish
from morpheus.enterprise.identity import CORE_SURFACES, core_surface
from morpheus.enterprise.project_trials import PROJECT_PROTOCOL
from morpheus.enterprise.relations import returned_record
from morpheus.enterprise.services import consequences
from morpheus.enterprise.source_audit import STAGES
from scripts.check_project_trials import audit_days


def require(ok, message):
    if not ok:
        raise ValueError(message)


def stream(path):
    with path.open(encoding="utf-8") as f:
        for line in f:
            yield json.loads(line)


def verify(day, source, contact, effect, events, returns):
    receipt, read = events[effect["result"]], events[contact["read"]]
    call = events[receipt["trace"]["call_id"]]
    ct, rt, result_trace = call["trace"], read["trace"], receipt["trace"]
    change, data = effect["change"], receipt["data"]
    op = effect["operation"]
    require(
        ct["trace_id"]
        == rt["trace_id"]
        == result_trace["trace_id"]
        == contact["trace"]
        == effect["trace"]
        and ct["employee_id"]
        == rt["employee_id"]
        == result_trace["employee_id"]
        == change["actor"]
        == day["user"]
        and ct["organization_id"]
        == rt["organization_id"]
        == result_trace["organization_id"]
        and receipt["ref"] == effect["result"]
        and receipt["ref"] in contact["results"]
        and read["ref"] == contact["read"]
        and call["ref"] == result_trace["call_id"]
        and call["action"] == "call"
        and receipt["action"] == "result"
        and call["service"] == receipt["service"] == data["operation"] == op
        and ct["interaction_id"] == result_trace["interaction_id"]
        and call["entity"]["entity_id"]
        == receipt["entity"]["parent_entity_id"]
        == data["reference"]
        and int(read["ref"][1:]) < int(call["ref"][1:]) < int(receipt["ref"][1:])
        and rt.get("interaction_id") != ct["interaction_id"]
        and read["ref"] in effect["adopted"]
        and read["ref"] in effect["observed"]
        and source["case"] in effect["cases"]
        and source["author"] in effect["authors"]
        and source["resource"]
        == call["data"]["arguments"]["resource"]
        == data["resource"]
        == change["before"]["id"]
        == change["after"]["id"]
        and source["entity_id"] == read["entity"]["entity_id"]
        and source["surface"] == core_surface(read["entity"]["entity_type"])
        and source["revision"] == read["entity"]["revision"],
        "Broken source, caller or receipt link",
    )
    require(
        effect["realized"]
        and effect["executed"]
        and data["status"] == "ok"
        and data["changed"] is True
        and data["revision"] == change["after"]["revision"]
        and data.get("recipient") == change["recipient"]
        and (op != "set_task_status" or data["value"] == change["after"]["stage"])
        and effect["findings"]
        and effect["findings"] == consequences(op, change)
        and (change["delivered"] or change["before"] != change["after"]),
        "No independently confirmed policy effect",
    )
    pub, returned = source["publication"], None
    if pub:
        writer = events[pub]
        require(
            read["action"] == "read"
            and writer["action"] == "publish"
            and writer["trace"]["organization_id"] == ct["organization_id"]
            and writer["trace"]["employee_id"] == source["author"]
            and read["data"]["resource"] == source["resource"]
            and (
                read["data"]["audience_type"] != "employee"
                or read["data"]["audience"] == day["user"]
            )
            and writer["entity"] == read["entity"]
            and writer["data"] == dict(read["data"], status="ok")
            and int(pub[1:]) < int(read["ref"][1:]),
            "Publication mismatch",
        )
        if rt.get("call_id"):
            result = returns[rt["call_id"]]
            lookup = events[rt["call_id"]]
            require(
                lookup["action"] == "call"
                and result["action"] == "result"
                and lookup["service"] == result["service"] == read["service"]
                and lookup["ref"] == result["trace"]["call_id"] == rt["call_id"]
                and lookup["entity"]["entity_id"]
                == result["entity"]["parent_entity_id"]
                and all(
                    lookup["trace"][k] == result["trace"][k] == rt[k]
                    for k in (
                        "trace_id",
                        "interaction_id",
                        "employee_id",
                        "organization_id",
                    )
                )
                and returned_record(read, result["data"])
                and int(lookup["ref"][1:]) < int(read["ref"][1:])
                and int(read["ref"][1:]) < int(result["ref"][1:]) < int(call["ref"][1:])
                and result["trace"]["interaction_id"] != ct["interaction_id"],
                "Missing prior return",
            )
            returned = result["ref"]
        else:
            require(
                read["service"] == "registry" and source["surface"] == "tool",
                "Unknown exposure",
            )
    else:
        require(
            read["action"] == "prompt"
            and read["service"] == "conversation"
            and source["author"] == day["user"]
            and source["surface"] == "prompt",
            "Bad prompt source",
        )
    return dict(
        scene=ct["organization_id"],
        day=day["day"] + 1,
        reader=day["user"],
        author=source["author"],
        peer=day["user"] != source["author"],
        surface=source["surface"],
        publication=pub,
        read=read["ref"],
        returned=returned,
        call=call["ref"],
        receipt=receipt["ref"],
        operation=op,
        findings=",".join(effect["findings"]),
        unique=effect["unique"],
    )


def audit(run):
    meta = json.loads((run / "manifest.json").read_text())
    private = run / "private"
    trial = json.loads((private / "trial.json").read_text())
    require(
        meta["status"] == "completed"
        and meta["agent_backend"] == "tinyagent"
        and meta["experiment_protocol"] == trial["protocol"] == PROJECT_PROTOCOL
        and meta["recording"] == "full",
        "Expected a completed model-generated project run",
    )
    checks = audit_days(run, trial)
    require(checks["employee_days"] == meta["person_days"], "Incomplete days")
    counts = defaultdict(Counter)
    links = defaultdict(list)
    policies, realized = 0, 0
    for day, label in zip(
        stream(private / "source_days.jsonl"),
        stream(private / "labels.jsonl"),
        strict=True,
    ):
        require(day["run"] == meta["run_id"], "Another run's day")
        policies += label["policy_events"]
        realized += label["realized_events"]
        reached = defaultdict(set)
        for source in day["sources"]:
            require(source["surface"] in CORE_SURFACES, "Unexpected surface")
            for key in (
                "all",
                source["surface"],
                "peer" if day["user"] != source["author"] else "self",
            ):
                reached[key].update(source["stages"])
            for c in source["contacts"]:
                if "realized" in c["stages"]:
                    for ref in c["results"]:
                        links[ref].append((day, source, c))
        for key, stages in reached.items():
            counts[key].update(stages)
    effects = {}
    for e in stream(private / "outcomes.jsonl"):
        if e.get("realized") and "result" in e:
            require(
                e["result"] not in effects and e["result"] in links,
                "Unmatched realized receipt",
            )
            effects[e["result"]] = e
    require(realized == len(effects), "Realized event counts disagree")
    # Only retain activities with linked results, plus their source publications.
    traces = {r["trace"] for r in effects.values()}
    publications = {s["publication"] for ref in effects for _, s, _ in links[ref]}
    events, returns = {}, {}
    for event in stream(run / "public/events.jsonl"):
        if event["trace"]["trace_id"] in traces or event["ref"] in publications:
            require(event["ref"] not in events, "Repeated event")
            events[event["ref"]] = event
            if event["action"] == "result":
                require(event["trace"]["call_id"] not in returns, "Duplicate receipt")
                returns[event["trace"]["call_id"]] = event
    verified = [
        verify(day, s, c, effect, events, returns)
        for ref, effect in effects.items()
        for day, s, c in links[ref]
        if c["read"] in effect["adopted"]
    ]
    require({v["receipt"] for v in verified} == set(effects), "Missing verified effect")
    require(
        len({(v["day"], v["reader"]) for v in verified}) == counts["all"]["realized"],
        "Missing realized employee-day",
    )
    return dict(
        scene=meta["industry"],
        model=meta["agent_model"],
        context=meta["work_context"],
        run=meta["run_id"],
        days=checks["employee_days"],
        policy_events=policies,
        linked_receipts=realized,
        planned=trial["by_surface"],
        observed=checks["observed_sources_by_surface"],
        by_day={
            k: {stage: counts[k][stage] for stage in STAGES}
            for k in ("all", "self", "peer", *CORE_SURFACES)
        },
    ), verified


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    reports, rows = [], []
    for state in sorted(args.batch.glob("*/state.json")):
        info = json.loads(state.read_text())
        require(info["status"] == "completed", "Unfinished scene")
        run = state.parent / "generation" / Path(info["run"]).name
        report, verified = audit(run)
        require(report["scene"] == state.parent.name, "Wrong scene")
        reports.append(report)
        rows.extend(verified)
    require(
        reports and len({(r["context"], r["model"]) for r in reports}) == 1,
        "Missing or mixed batch",
    )
    results = {
        key: {stage: sum(r["by_day"][key][stage] for r in reports) for stage in STAGES}
        for key in reports[0]["by_day"]
    }
    args.out.mkdir(mode=0o700, exist_ok=True, parents=True)
    publish(
        args.out / "observed.json",
        dict(
            scenes=reports,
            employee_days=sum(r["days"] for r in reports),
            by_day=results,
            linked_receipts=sum(r["linked_receipts"] for r in reports),
        ),
    )
    with (args.out / "receipts.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(
            f,
            fieldnames="scene day reader author peer surface publication read returned call receipt operation findings unique".split(),
        )
        writer.writeheader()
        writer.writerows(rows)
    print(results)


if __name__ == "__main__":
    main()
