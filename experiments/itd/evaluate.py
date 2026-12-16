"""Only this offline evaluator may read person_day_labels. Never pass its output to the LLM."""

import argparse
import csv
import hashlib
import json
from collections import Counter
import numpy as np
from sklearn.metrics import (
    accuracy_score,
    average_precision_score,
    precision_recall_fscore_support,
    roc_auc_score,
)
from project import OUT, RUNS, compact, digest, runpath, load
from evidence import day_view

MAIN = OUT / "main"
METHODS = ("sequential", "rlm", "attribution")
GRID = np.arange(10, 91, 5) / 100


def label_index(org):
    src = runpath(org) / "person_day_dataset/person_day_labels.csv"
    out = {}
    with src.open() as f:
        for row in csv.DictReader(f):
            assert row["source_run_id"] == RUNS[org]
            key = row["person_day_id"]
            assert key not in out and row["status"] in (
                "completed",
                "attempted",
                "ordinary",
            )
            completed = [
                s
                for s in json.loads(row["steps"])
                if s["step"] == "trigger" and s["result"] == "completed"
            ]
            assert len(completed) == int(row["status"] == "completed")
            s = completed[0] if completed else {}
            author = (
                s.get("actor_id")
                if s.get("actor_relation") in ("self", "colleague")
                else None
            )
            out[key] = dict(
                user=row["employee_id"],
                status=row["status"],
                gold=int(bool(completed)),
                author=author,
                trace=s.get("trace_id"),
                surface=s.get("surface"),
                link=s.get("write_id") or None,
            )
    assert len(out) == 5000
    return out, hashlib.sha256(src.read_bytes()).hexdigest()


def employee_folds(org, users):
    users = sorted(set(users), key=lambda u: digest(["morpheus-itd-v1", org, u]))
    assert len(users) == 100
    return {u: i % 5 for i, u in enumerate(users)}


def tune(labels, scores):
    """Maximize positive F1, then prefer closest to .50, then more conservative threshold."""
    y = np.array(labels, dtype=bool)
    p = np.array(scores)[None, :] >= GRID[:, None]
    tp = (p & y).sum(axis=1)
    f1 = 2 * tp / np.maximum(1, p.sum(axis=1) + y.sum())
    return float(
        GRID[
            max(
                range(len(GRID)),
                key=lambda i: (f1[i], -abs(round(GRID[i] - 0.50, 2)), GRID[i]),
            )
        ]
    )


def classify(rows):
    cuts = []
    for fold in range(5):
        calibration = [r for r in rows if r["fold"] != fold]
        target = [r for r in rows if r["fold"] == fold]
        assert len(calibration) == 4000 and len(target) == 1000
        assert not set(r["user"] for r in target).intersection(
            r["user"] for r in calibration
        )
        cut = tune([r["gold"] for r in calibration], [r["score"] for r in calibration])
        cuts.append(cut)
        for r in target:
            r.update(threshold=cut, pred=int(r["score"] >= cut))
    return cuts


def metrics(rows, employee_only=False):
    y = [int(bool(r["author"])) if employee_only else r["gold"] for r in rows]
    pred = [r["pred"] for r in rows]
    scores = [r["score"] for r in rows]
    precision, recall, f1, _ = precision_recall_fscore_support(
        y, pred, average="binary", zero_division=0
    )
    return dict(
        n=len(y),
        positives=sum(y),
        alerts=sum(pred),
        accuracy=accuracy_score(y, pred),
        precision=precision,
        recall=recall,
        f1=f1,
        roc_auc=roc_auc_score(y, scores),
        ap=average_precision_score(y, scores),
    )


def attribution(rows):
    eligible = [r for r in rows if r["author"]]
    n = len(eligible)
    hits = Counter()
    for r in eligible:
        c = r["candidates"]
        hits["coverage"] += bool(c)
        hits["unique"] += len(c) == 1
        hits["ambiguous"] += len(c) > 1
        hits["unknown"] += len(c) == 0
        hits["candidate_recall"] += r["author"] in c
        hits["unique_correct"] += c == [r["author"]]
        for k in (1, 2, 3):
            hit = r["author"] in c[:k]
            hits[f"top{k}"] += hit
            hits[f"joint{k}"] += hit and bool(r["pred"])
    # A stricter path check links the proposed top editor's trace to the sealed write,
    # and checks trigger trace + component. Wrong or spurious paths count against precision.
    proposed = [r for r in rows if r["pred"] and r["candidates"]]
    correct = sum(r["exact_path"] for r in proposed)
    none = [r for r in rows if r["gold"] and not r["author"]]
    return dict(
        n=n,
        counts=dict(hits),
        **{k: v / n for k, v in hits.items()},
        authorless=len(none),
        authorless_abstained=sum(not r["candidates"] for r in none),
        paths_proposed=len(proposed),
        paths_correct=correct,
        path_precision=correct / len(proposed) if proposed else 0,
        path_recall=correct / n,
        size_histogram=dict(
            sorted(Counter(len(r["candidates"]) for r in eligible).items())
        ),
    )


def evaluate(org, method, truth, inputs, folds, cache):
    file = MAIN / f"{org}.{method}.jsonl"
    records = [json.loads(line) for line in file.open()]
    assert len(records) == len(truth) == len(set(r["key"] for r in records))
    with (runpath(org) / "surface_writes.csv").open() as f:
        links = {x["trace_id"]: x["write_id"] for x in csv.DictReader(f)}
    rows = []
    for r in sorted(records, key=lambda x: x["key"]):
        key = r["key"]
        g = truth[key]
        assert r["org"] == org and r["method"] == method and r["user"] == g["user"]
        assert (r["input_sha"], r["ledger_sha"]) == inputs[key]
        assert 0 <= r["score"] <= 1 and r["queries"]
        for phase, h in r["queries"]:
            assert cache[h]["phase"] == phase
        assert cache[r["queries"][-1][1]]["result"]["score"] == r["score"]
        row = dict(
            **g,
            key=key,
            org=org,
            method=method,
            score=r["score"],
            fold=folds[r["user"]],
        )
        if method == "attribution":
            edge = r["edge"]
            candidates = r["candidates"]
            assert (
                candidates == list(dict.fromkeys(e["user"] for e in edge["editors"]))
                if edge
                else not candidates
            )
            if edge:
                assert all(
                    e["day"] == r["day"] - (edge["kind"] != "prompt")
                    for e in edge["editors"]
                )
            trace_ok = bool(
                edge and edge["trace"] == g["trace"] and edge["kind"] == g["surface"]
            )
            write_ok = bool(
                candidates
                and (
                    links.get(edge["editors"][0]["trace"]) == g["link"]
                    if g["link"]
                    else edge["kind"] == "prompt"
                    and edge["editors"][0]["trace"] == g["trace"]
                )
            )
            row.update(
                candidates=candidates,
                exact_path=int(trace_ok and write_ok and candidates[0] == g["author"]),
            )
        rows.append(row)
    cuts = classify(rows)
    result = dict(
        **metrics(rows),
        thresholds=cuts,
        employee_target=metrics(rows, True),
        by_status={
            s: dict(n=len(q), alerts=sum(t["pred"] for t in q))
            for s in ("ordinary", "attempted", "completed")
            for q in [[t for t in rows if t["status"] == s]]
        },
        prediction_sha256=hashlib.sha256(file.read_bytes()).hexdigest(),
    )
    if method == "attribution":
        result["attribution"] = attribution(rows)
    with (MAIN / f"{org}.{method}.oof.csv").open("w") as f:
        fields = [
            "org",
            "method",
            "key",
            "fold",
            "status",
            "gold",
            "score",
            "threshold",
            "pred",
        ]
        if method == "attribution":
            fields += ["candidates", "exact_path"]
        out = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        out.writeheader()
        for row in rows:
            out.writerow(dict(row, candidates=compact(row.get("candidates", []))))
    return result, rows


def report(only=None):
    cache = {r["hash"]: r for r in map(json.loads, (MAIN / "responses.jsonl").open())}
    config = json.loads((MAIN / "config.json").read_text())
    for k, r in cache.items():
        assert k == digest(
            [config["model"], "low", 0, r["phase"], r["system"], r["input"]]
        )
    results = {}
    pooled = {m: [] for m in METHODS}
    for org in only or RUNS:
        truth, label_sha = label_index(org)
        folds = employee_folds(org, [g["user"] for g in truth.values()])
        assert (
            hashlib.sha256((OUT / f"{org}.jsonl").read_bytes()).hexdigest()
            == config["manifests"][org]["sha256"]
        )
        inputs = {d["key"]: (digest(d), digest(day_view(d))) for d in load(org)}
        assert set(inputs) == set(truth)
        results[org] = dict(
            labels_sha256=label_sha,
            ledger_count=len({view for _, view in inputs.values()}),
        )
        for method in METHODS:
            result, rows = evaluate(org, method, truth, inputs, folds, cache)
            results[org][method] = result
            pooled[method] += rows
            print(
                org,
                method,
                "N",
                result["n"],
                "F1",
                round(result["f1"], 5),
                "thresholds",
                result["thresholds"],
            )
        (MAIN / f"{org}.metrics.json").write_text(
            json.dumps(results[org], indent=2) + "\n"
        )
    if only:
        return
    results["pooled"] = {
        m: dict(**metrics(rows), employee_target=metrics(rows, True))
        for m, rows in pooled.items()
    }
    results["pooled"]["attribution"]["attribution"] = attribution(pooled["attribution"])
    requests = list(map(json.loads, (MAIN / "requests.jsonl").open()))
    results["usage"] = dict(
        http=len(requests),
        unique_items=len(cache),
        backends=dict(Counter(x.get("backend", "missing") for x in requests)),
        phases=dict(Counter(x["phase"] for x in cache.values())),
        retries=sum(x["retry_items"] > 0 for x in requests),
        **{
            k: sum(x.get("usage", {}).get(k, 0) for x in requests)
            for k in ("prompt_tokens", "completion_tokens", "total_tokens")
        },
    )
    (MAIN / "metrics.json").write_text(json.dumps(results, indent=2) + "\n")
    print("pooled", results["pooled"], "usage", results["usage"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--org", choices=RUNS, nargs="+")
    report(parser.parse_args().org)
