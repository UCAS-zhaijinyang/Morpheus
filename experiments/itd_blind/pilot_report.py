"""Reconcile real model usage with frozen pilot decisions. No provider access."""

from collections import Counter, defaultdict
import json
from .public import METHODS, ORGS, OUT, Corpus, file_hash, write
from .indexed import IndexedInvestigation
from .run import results
from .score import evaluate, source_metrics


def rows(path):
    with path.open() as f:
        yield from map(json.loads, f)


def total(records):
    usage = Counter()
    for r in records:
        u = r.get("usage")
        if not u or u["total_tokens"] != u["prompt_tokens"] + u["completion_tokens"]:
            raise ValueError("unmetered or inconsistent request in log")
        usage["requests"] += 1
        usage["tokens"] += u["total_tokens"]
        usage["prompt"] += u["prompt_tokens"]
        usage["completion"] += u["completion_tokens"]
        usage["prompt_cached"] += u.get("prompt_cache_hit_tokens", 0)
        usage["invalid"] += int(not r.get("valid"))
    return dict(usage)


def inspect_history(corpus, row, calls, final_input):
    """After scoring only. Editor identity is insufficient to prove causal attribution."""
    a = IndexedInvestigation(corpus, corpus.window(row["user"], row["day"]))
    selected = defaultdict(set)
    for q in calls:
        if q["tool"] in {"get_entity_history", "get_entity_editors"}:
            selected[q["tool"], q["ref"]].add(q.get("page", 0))
    details = []
    for (tool, ref), pages in selected.items():
        count = a.lookup(dict(tool=tool, ref=ref))["pages"]
        matching = [
            i
            for i in range(count)
            if any(
                e["editor"] == row["author"]
                for e in a.lookup(dict(tool=tool, ref=ref, page=i))["edits"]
            )
        ]
        if matching:
            details.append(
                dict(
                    tool=tool,
                    ref=ref,
                    pages=count,
                    seen_pages=sorted(pages),
                    annotated_editor_pages=matching,
                )
            )
    displayed = any(
        editor == row["author"] for _, _, editor in final_input["today"]["edit_refs"]
    )
    if displayed != any(
        set(x["seen_pages"]) & set(x["annotated_editor_pages"]) for x in details
    ):
        raise ValueError("observed editor references disagree")
    return dict(
        org=corpus.org,
        day=row["day"],
        editor_in_returned_records=displayed,
        matching_queries=details,
    )


def reconcile(name):
    root = OUT / "pilot" / name
    summary = evaluate(root, True)
    evaluated = OUT / "evaluation/pilot" / name
    successful, recorded, days, fingerprints = [], [], [], {}
    by_method = defaultdict(list)
    tool_usage = Counter()
    views = {}
    diagnostic = []
    for org in ORGS:
        folder = root / org
        config = json.loads((folder / "config.json").read_text())
        if config["model"] != "deepseek-v4.1-flash" or config["effort"] != "low":
            raise ValueError("different pilot configuration")
        logs = []
        other = "direct" if name == "structured" else "indexed"
        for source in (name, other):
            path = OUT / "pilot" / source / org / "requests.jsonl"
            if not path.exists():
                if name == "indexed_live" and source == other and org != "internet":
                    continue
                raise FileNotFoundError(path)
            fingerprints[str(path.relative_to(OUT))] = file_hash(path)
            for r in rows(path):
                if source == "direct" and r["phase"] == "blind.morpheus":
                    continue
                logs.append(r)
        recorded.extend(logs)
        accepted = {r["request_hash"]: r for r in logs if r.get("valid")}
        responses = {r["hash"]: r for r in rows(folder / "responses.jsonl")}
        pred = results(folder / "predictions.jsonl")
        queries = {key for r in pred.values() for _, key in r["queries"]}
        if set(responses) != queries:
            raise ValueError("unused or missing cached response")
        if {r["request_hash"] for r in responses.values()} != set(accepted):
            raise ValueError("usage and frozen requests disagree")
        for reply in responses.values():
            receipt = accepted[reply["request_hash"]]
            if receipt["hash"] != reply["hash"] or receipt["phase"] != reply["phase"]:
                raise ValueError("request receipt mismatch")
            successful.append(receipt)
            method = receipt["phase"].split(".")[-1]
            by_method["sequential" if method == "summary" else method].append(receipt)
        for r in rows(evaluated / f"{org}.morpheus.jsonl"):
            user, day = r["user"], r["day"]
            views[(org, user, day)] = pred[user, day, "morpheus"]["view"]
            investigation = pred[user, day, "morpheus"]
            calls = [
                q
                for _, key in investigation["queries"]
                for q in responses[key]["result"].get("requests", [])
            ]
            if r["author"] and name == "indexed_live":
                last_input = responses[investigation["queries"][-1][1]]["input"]
                diagnostic.append(inspect_history(Corpus(org), r, calls, last_input))
            tool_usage["total"] += len(calls)
            tool_usage["repeated_in_day"] += len(calls) - len(
                {json.dumps(q, sort_keys=True) for q in calls}
            )
            tool_usage["days"] += 1
            tool_usage["days_using_all_four_turns"] += (
                len(investigation["queries"]) == 4
            )
            days.append(
                dict(
                    org=org,
                    day=day,
                    gold=r["gold"],
                    author=r["author"],
                    ranked=r["ranked"],
                    pred=r["pred"],
                    scores={m: pred[user, day, m]["score"] for m in METHODS},
                )
            )
    attribution = source_metrics(days)
    for r in days:
        r["has_employee_source"] = bool(r.pop("author"))
        r["nominees"] = len(r.pop("ranked"))
        r.pop("pred")
    return dict(
        protocol=summary["protocol"],
        days=days,
        fixed=summary["pooled"],
        attribution=attribution,
        tool_usage=dict(tool_usage),
        posthoc_edit_pages_zero_based=diagnostic,
        recorded=total(recorded),
        accepted=total(successful),
        accepted_by_method={m: total(by_method[m]) for m in METHODS},
        backends=sorted({r["backend"] for r in successful}),
        log_hashes=fingerprints,
    ), views


def report():
    old, previous = reconcile("structured")
    new, current = reconcile("indexed_live")
    if previous != current or len(current) != 6:
        raise ValueError("pilot cohort mismatch")
    return dict(
        scope="Six paired employee-days, only three employees. Integration checks only.",
        threshold=0.5,
        effort="low",
        previous=old,
        indexed=new,
        accepted_token_reduction=1
        - new["accepted"]["tokens"] / old["accepted"]["tokens"],
        metering="Accepted counts cover exactly the successful provider calls backing the frozen predictions, including reused calls once. Recorded counts also include rejected responses from the request logs. One interrupted diagnostic request has no usage record. A concurrent request may also have been cancelled in flight. The indexed recorded total is a lower bound, not a billing statement.",
        compatibility="The RLM parser accepts arguments in a separate field. A full final verdict may omit the redundant FINAL marker. All final predictions passed offline replay under the current parser. No outcome labels were loaded by the detectors.",
    )


if __name__ == "__main__":
    result = report()
    write(OUT / "indexed_pilot.json", result)
    print(json.dumps(result["indexed"], indent=2))
