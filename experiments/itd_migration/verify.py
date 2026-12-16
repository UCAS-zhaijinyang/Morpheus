"""Offline replay and evaluation. Refuse any incomplete or mismatched input."""

import asyncio
import csv
from collections import Counter, defaultdict
import hashlib
import json

from detect import METHODS, OUT, RUNS, TARGET, Study, account, config, configure, groups
from project import compact, digest, runpath
from client import WIRE
from evaluate import classify, employee_folds, label_index, metrics


def predictions(org, method):
    with (TARGET / f"{org}.{method}.jsonl").open() as f:
        rows = list(map(json.loads, f))
    if (
        len(rows) != 5000
        or len({r["key"] for r in rows}) != 5000
        or any(r["org"] != org or r["method"] != method for r in rows)
    ):
        raise ValueError(f"incomplete {org}/{method}")
    return {r["key"]: r for r in rows}


class Offline:
    def __init__(self, cfg):
        self.model = cfg["model"]
        self.calls = Counter()
        with (TARGET / "responses.jsonl").open() as f:
            self.saved = {r["hash"]: r for r in map(json.loads, f)}

    async def request(self, phase, system, data, valid, audit):
        key = digest([self.model, "low", 0, phase, WIRE + system, data])
        record = self.saved[key]
        if (
            record["input"] != data
            or record["phase"] != phase
            or record["system"] != WIRE + system
            or not valid(record["result"])
        ):
            raise ValueError("incompatible response")
        self.calls[key] += 1
        audit.append([phase, key])
        return record["result"]


async def replay():
    configure()
    cfg = json.loads((TARGET / "config.json").read_text())
    if cfg != config():
        raise ValueError("configuration mismatch")
    cache = Offline(cfg)
    report = {}
    for org in RUNS:
        people = groups(org)
        report[org] = {}
        for method in METHODS:
            pending = predictions(org, method)

            def check(day, reply):
                row = pending.pop(day["key"])
                if row["input_sha"] != digest(day) or any(row[k] != v for k, v in reply.items()):
                    raise ValueError("replay failed")

            for seq in people.values():
                await account(Study(cache), seq, method, check)
            if pending:
                raise ValueError("unreplayed decision")
            report[org][method] = 5000
            print("Replayed", org, method, flush=True)
    report.update(
        logical_queries=sum(cache.calls.values()),
        distinct_responses=len(cache.calls),
        unused_responses=len(set(cache.saved) - set(cache.calls)),
    )
    return report


def source_rank(edge, editing):
    """Optional recency benchmark only. Primary result abstains on a tied revision."""
    if not edge:
        return []
    if edge["kind"] == "prompt":
        return edge["candidates"]
    candidates = edge["candidates"]
    return sorted(
        candidates, key=lambda c: (editing[c["trace"]]["sim_time"], digest(c["trace"])), reverse=True
    )


def summarize_sources(rows):
    eligible = [r for r in rows if r["author"]]
    hits = Counter()
    for r in eligible:
        c = r["ranked"]
        hit = r["author"] in c
        hits["candidate_hit"] += hit
        hits["ambiguous"] += r["ambiguous"]
        hits["unique_correct"] += r["unique_correct"]
        hits["unique_joint"] += r["unique_correct"] and r["pred"]
        hits["unique_path_joint"] += r["exact_path"] and r["pred"]
        hits["random_top1"] += (1 / len(c)) if hit else 0
        for k in (1, 2, 3):
            hits[f"recency_top{k}"] += r["author"] in c[:k]
            hits[f"recency_joint{k}"] += r["pred"] and r["author"] in c[:k]
    none = [r for r in rows if r["gold"] and not r["author"]]
    proposed = sum(bool(r["unique_employee"]) and r["pred"] for r in rows)
    n = len(eligible)
    return dict(
        eligible=n,
        counts=dict(hits),
        rates={k: v / n if n else None for k, v in hits.items()},
        unknown_source_completions=len(none),
        unknown_without_name=sum(not r["unique_employee"] for r in none),
        alerted_single_paths=proposed,
        exact_path_precision=hits["unique_path_joint"] / proposed if proposed else None,
    )


def evaluate(org):
    # This is the first time that evaluation labels and the private journal IDs are opened.
    labels, sha = label_index(org)
    folds = employee_folds(org, [r["user"] for r in labels.values()])
    with (runpath(org) / "surface_writes.csv").open() as f:
        write_ref = {r["trace_id"]: r["write_id"] for r in csv.DictReader(f)}
    with (OUT / org / "edits.jsonl").open() as f:
        editing = {r["trace_id"]: r for r in map(json.loads, f)}
    res = {"labels_sha256": sha, "status": Counter(r["status"] for r in labels.values())}
    all_rows = {}
    for method in METHODS:
        pred = predictions(org, method)
        if set(pred) != set(labels):
            raise ValueError("prediction set changed")
        rows = []
        for key, p in sorted(pred.items()):
            g = labels[key]
            r = dict(
                key=key,
                org=org,
                method=method,
                user=g["user"],
                fold=folds[g["user"]],
                gold=g["gold"],
                status=g["status"],
                author=g["author"],
                score=p["score"],
            )
            if method == "attribution":
                edge = p["edge"]
                sources = source_rank(edge, editing)
                ranked = list(dict.fromkeys(c["user"] for c in sources))
                unique = sources[0] if len(sources) == 1 else None
                identified = bool(unique and g["author"] and unique["user"] == g["author"])
                exact = bool(
                    identified
                    and edge["trace"] == g["trace"]
                    and edge["kind"] == g["surface"]
                    and (
                        unique["trace"] == g["trace"]
                        if edge["kind"] == "prompt"
                        else g["link"] and write_ref.get(unique["trace"]) == g["link"]
                    )
                )
                r.update(
                    ranked=ranked,
                    ambiguous=len(sources) > 1,
                    unique_employee=unique["user"] if unique else "",
                    unique_correct=identified,
                    exact_path=exact,
                )
            rows.append(r)
        cuts = classify(rows)
        res[method] = dict(**metrics(rows), thresholds=cuts)
        if method == "attribution":
            res["sources"] = summarize_sources(rows)
        all_rows[method] = rows
        with (TARGET / f"{org}.{method}.oof.csv").open("w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0]))
            writer.writeheader()
            for row in rows:
                writer.writerow({k: compact(v) if isinstance(v, list) else v for k, v in row.items()})
    return res, all_rows


def main():
    replayed = asyncio.run(replay())
    all_rows = defaultdict(list)
    report = {}
    daily = defaultdict(Counter)
    for org in RUNS:
        res, rows = evaluate(org)
        report[org] = res
        labels = {r["key"]: r["gold"] for r in rows["attribution"]}
        for days in groups(org).values():
            for d in days:
                daily[digest(d["ledger"])][labels[d["key"]]] += 1
        for m, items in rows.items():
            all_rows[m].extend(items)
    report["total"] = {m: metrics(rows) for m, rows in all_rows.items()}
    report["total"]["sources"] = summarize_sources(all_rows["attribution"])
    report["total"]["status"] = Counter(r["status"] for r in all_rows["attribution"])
    with (TARGET / "requests.jsonl").open() as f:
        logs = list(map(json.loads, f))
    report["usage"] = dict(
        recorded_http=len(logs),
        retries=sum(r["attempt"] > 0 for r in logs),
        provider_tokens=sum((r.get("usage") or {}).get("total_tokens", 0) for r in logs),
        statuses=Counter(str(r.get("http")) for r in logs),
        **replayed,
    )
    report["distinct_ledgers"] = len(daily)
    report["mixed_ledgers"] = sum(len(c) > 1 for c in daily.values())
    report["source"] = {o: json.loads((OUT / o / "manifest.json").read_text()) for o in RUNS}
    report["configuration"] = json.loads((TARGET / "config.json").read_text())
    report["predictions_sha256"] = {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(TARGET.glob("*.jsonl"))
    }
    (TARGET / "metrics.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report["total"], indent=2), report["usage"])


if __name__ == "__main__":
    main()
