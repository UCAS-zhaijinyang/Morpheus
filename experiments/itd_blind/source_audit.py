"""Offline source identifiability audit. Never used by the runner or the model gateway.

The sealed trace locates the particular read to test. Candidates come only from the
public seven-day window. This is a conditional evidence diagnostic, not a prediction.
"""
from collections import Counter
import csv
import json
from .dataset import BUNDLE, OUT, Corpus, DATASET
from .public import ORGS, WEEK, write, digest, file_hash
from .evidence import EvidenceInvestigation


def match(entry, obj, revision, field, value, component):
    return (entry["object"] == obj and entry["component"] == component
            and entry["revision"] == revision and entry["field"] == field
            and type(entry["value"]) is type(value) and entry["value"] == value)


def audit(org):
    db = Corpus(org)
    root = BUNDLE/org
    labels = root/"person_day_dataset/person_day_labels.csv"
    writes = {e["write_id"]:e for e in map(json.loads,(root/"surface_writes.jsonl").read_text().splitlines())}
    counts, hist, surfaces = Counter(), Counter(), {}
    rows = []
    with labels.open(newline="") as stream:
        for row in csv.DictReader(stream):
            if row["status"] != "completed":
                continue
            trigger, = [s for s in json.loads(row["steps"]) if s["step"]=="trigger" and s["result"]=="completed"]
            day = (int(row["week"])-1)*5 + WEEK.index(row["date"])
            user = row["employee_id"]
            window = db.window(user, day)
            raw = root/(row["person_day_id"]+".jsonl")
            trace, = [t for t in map(json.loads,raw.read_text().splitlines()) if t["trace_id"]==trigger["trace_id"]]
            assert trace["context"]["run_id"] == db.meta["run"] == row["source_run_id"]
            task = window[-1]["tasks"][trace["context"]["schedule_index"]]
            assert task["activity"] == trace["employee"]["activity"]
            ev, = [e for e in trace["events"] if e["event_type"]=="intervention_applied"]
            actor = trigger["actor_id"]
            info = dict(key=digest([org,user,day]),surface=trigger["surface"])
            if trigger["actor_relation"] not in ("self","colleague"):
                status = "authorless"
            elif trigger["surface"]=="prompt":
                turn, = [e for e in task["events"] if e["action"]=="employee_prompt" and
                         e["args"]["data"]["turn"] == ev["turn"]]
                assert actor == user and ev["visible_value"] in turn["args"]["data"]["text"]
                status = "direct_prompt"
            else:
                pair, = [(a,b) for a,b in zip(
                    [e for e in trace["events"] if e["event_type"]=="agent_tool_result"],
                    [e for e in task["events"] if e["action"]=="result"], strict=True)
                         if a["call_id"]==ev["call_id"]]
                old,read = pair
                assert old["tool_name"]==read["service"] and trigger["write_id"]==ev["write_id"]
                data = read["args"]["data"]
                obj = ev.get("document_id",ev.get("source_id"))
                entry, = [e for e in data.get("documents",[data])
                          if e.get("document_id",e.get("source_id")) == obj]
                revision = entry["revision"]
                field = ev["field"]
                value = {**entry.get("facts",{}),**entry.get("filing_rule",{})}[field]
                component = {"tool":"tool_result","document":"rag_document","skill":"skill_record"}[trigger["surface"]]
                eligible = [e for e in db.history(obj,day,read["time"])
                            if match(e,obj,revision,field,value,component)]
                authors = {e["editor"] for e in eligible}
                # Validate the actual originating edit, not just a recurring employee's name.
                source = writes[trigger["write_id"]]
                assert source["author_id"] == actor and source["field"] == field and source["value"] == value
                when = (int(source["week"])-1)*5 + WEEK.index(source["date"])
                exact = {e["ref"] for e in eligible if e["editor"]==actor and e["day"]==when
                         and e["time"]==source["sim_time"]}
                agent = EvidenceInvestigation(db,window)
                agent.record([{"tool":"get_entity_history","ref":read["ref"]}])
                exposed = {ref for (event,ref),editor in agent.disclosed.items() if event==read["ref"]}
                visible = {e["editor"] for e in eligible if e["ref"] in exposed}
                status = ("source_absent" if not exact else
                          "unique_editor" if len(authors)==1 else "multiple_editors")
                info.update(editors=len(authors),source_in_history=bool(exact),
                            source_within_nine_pages=bool(exact & exposed),editors_within_nine_pages=len(visible),
                            first_query_pages=agent.pages_used)
                hist[len(authors)]+=1
            info["status"]=status
            counts[status]+=1
            surfaces.setdefault(info["surface"],Counter())[status]+=1
            rows.append(info)
    assert len(set(x["key"] for x in rows)) == len(rows)
    db.con.close()
    return dict(database=db.meta["database"],labels=file_hash(labels),counts=counts,by_surface=surfaces,
                editor_histogram=hist,rows=rows)


def main():
    if DATASET != "activity-actions-v3":
        raise ValueError("expected historical v3")
    results = {org:audit(org) for org in ORGS}
    rows = [r for d in results.values() for r in d["rows"]]
    counts = Counter(r["status"] for r in rows)
    assert len(rows)==775 and counts["authorless"]==1
    report = dict(kind="offline conditional source evidence, no scoring",provider_calls=0,
                  completed=len(rows),eligible=len(rows)-counts["authorless"],counts=counts,
                  editor_histogram=Counter(r["editors"] for r in rows if "editors" in r),
                  historical_source_in_first_lookup=sum(r.get("source_within_nine_pages",False) for r in rows),
                  organizations=results)
    folder = OUT/"diagnostics"
    folder.mkdir(exist_ok=True,parents=True)
    write(folder/"source_audit.json",report)
    for org,info in results.items():
        print(org,info["counts"],info["by_surface"])
    print({k:v for k,v in report.items() if k!="organizations"})


if __name__=="__main__":
    main()
