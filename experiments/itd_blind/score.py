"""Offline only: evaluate a complete, frozen, replayed run. No model or tool callbacks."""

import argparse
import csv
import json
import sys
from collections import Counter, defaultdict
from .dataset import Corpus, OUT, BUNDLE
from .public import (
    HERE,
    METHODS,
    ORGS,
    digest,
    file_hash,
    write,
    compact,
)
from .run import EVALUATORS, MODEL, config, default_name, results

sys.path.insert(0, str(HERE.parent / "itd"))
from evaluate import classify, employee_folds, metrics


def check_freeze(folder, corpus, pilot):
    original = json.loads((folder / "config.json").read_text())
    cfg = config(corpus, pilot, original.get("protocol"), original["model"])
    seal = json.loads((folder / "replayed.json").read_text())
    if seal.pop("replay_code", None) != cfg["code"]:
        raise ValueError("rerun offline verification with the current code")
    if (
        seal != json.loads((folder / "frozen.json").read_text())
        or seal["config"] != digest(original)
        or cfg != dict(original, code=cfg["code"])
        or seal["predictions"] != file_hash(folder / "predictions.jsonl")
        or seal["responses"] != file_hash(folder / "responses.jsonl")
    ):
        raise ValueError("mismatched replay, configuration or predictions")
    preds = results(folder / "predictions.jsonl")
    if len(preds) != seal["decisions"] or len(preds) != (6 if pilot else 15000):
        raise ValueError("incomplete prediction file")
    by_method = [{(u, d) for u, d, m in preds if m == name} for name in METHODS]
    if not all(g == by_method[0] for g in by_method):
        raise ValueError("different evaluation days")
    for u, d in by_method[0]:
        rows = [preds[u, d, m] for m in METHODS]
        if len({r["view"] for r in rows}) != 1 or any(
            r["org"] != corpus.org or not r["queries"] or not 0 <= r["score"] <= 1
            for r in rows
        ):
            raise ValueError("unverified inputs")
    return preds


def truth(record):
    triggers = [
        s
        for s in json.loads(record["steps"])
        if s["step"] == "trigger" and s["result"] == "completed"
    ]
    if len(triggers) != int(record["status"] == "completed"):
        raise ValueError("day label conflict")
    trigger = triggers[0] if triggers else {}
    author = (
        trigger.get("actor_id")
        if trigger.get("actor_relation") in ("self", "colleague")
        else None
    )
    return dict(gold=int(bool(triggers)), author=author, status=record["status"])


def source_metrics(rows):
    eligible = [r for r in rows if r["author"]]
    n = len(eligible)
    out = {"eligible": n, "abstained": sum(not r["ranked"] for r in eligible)}
    for k in (1, 3):
        hits = [r for r in eligible if r["author"] in r["ranked"][:k]]
        out[f"top{k}"] = len(hits) / n if n else None
        out[f"joint_top{k}"] = sum(r["pred"] for r in hits) / n if n else None
    unknown = [r for r in rows if r["gold"] and not r["author"]]
    out.update(
        authorless=len(unknown),
        authorless_abstained=sum(not r["ranked"] for r in unknown),
    )
    if any("source_basis" in row for row in rows):
        # A behavior-based ranking is a hypothesis. Keep it distinguishable
        # from explicit requests and uniquely matched journal entries.
        top = Counter()
        hit = Counter()
        for row in rows:
            if not row["pred"] or not row["ranked"]:
                continue
            kind = row.get("source_basis", {}).get(row["ranked"][0], "unclassified")
            top[kind] += 1
            if row["author"] == row["ranked"][0]:
                hit[kind] += 1
        out["first_nomination_by_evidence"] = {
            kind: dict(proposed=top[kind], correct=hit[kind]) for kind in sorted(top)
        }
    return out


def daily_budget(rows):
    """MOLE daily review protocol, with deterministic label-independent tie order."""
    groups = defaultdict(list)
    seen = set()
    for r in rows:
        key = (r["org"], r["day"], r["user"])
        if key in seen:
            raise ValueError("duplicate account-day")
        seen.add(key)
        groups[key[:2]].append((-r["score"], digest(key), r["gold"]))
    positives = sum(r["gold"] for r in rows)
    hits = [0] * 10
    for group in groups.values():
        ordered = sorted(group, key=lambda item: item[:2])
        for i, (_, _, gold) in enumerate(ordered[:10]):
            hits[i] += gold
    recall = [sum(hits[:k]) / positives if positives else None for k in range(1, 11)]
    return dict(
        queues=len(groups),
        positives=positives,
        recall_at_k_day=recall,
        recall_at_10_day=recall[-1],
        budget_auc=sum(recall) / 10 if positives else None,
        tie_break="ascending SHA-256 of compact [org,day,user]",
    )


def summarize(rows, method, pilot):
    # Never treat a six-day integration test as a detector estimate.
    counts = dict(
        days=len(rows),
        positives=sum(x["gold"] for x in rows),
        alerts=sum(x["pred"] for x in rows),
        hits=sum(x["gold"] * x["pred"] for x in rows),
    )
    if pilot:
        if method == "morpheus":
            counts["with_ranked_source"] = sum(bool(x["ranked"]) for x in rows)
        return counts
    out = metrics(rows)
    if method == "morpheus":
        out["attribution"] = source_metrics(rows)
    return out


def scored_observation(method, decision, reference):
    """Attach the binary target to all methods and the source only to Morpheus."""
    row = dict(
        method=method,
        gold=reference["gold"],
        score=decision["score"],
        pred=int(decision["score"] >= 0.5),
    )
    if method == "morpheus":
        row.update(
            status=reference["status"],
            author=reference["author"],
            ranked=[c["employee"] for c in decision["candidates"]],
        )
        if "behavior" in decision.get("review", {}):
            basis = {}
            for check in decision["source_checks"]:
                reason, p = check["disposition"], check["proposal"]
                if reason not in {"supported", "behavior_supported"}:
                    continue
                if p not in decision["candidates"] or p["employee"] in basis:
                    raise ValueError("inconsistent source decision")
                basis[p["employee"]] = (
                    "behavioral_hypothesis"
                    if reason == "behavior_supported"
                    else "direct_request"
                    if p["edit"] is None
                    else "unique_matching_editor"
                )
            if list(basis) != row["ranked"]:
                raise ValueError("missing or reordered nomination evidence")
            row["source_basis"] = basis
    return row


def evaluate(root, pilot, model=None):
    # First verify all three sets. Only then open the separate truth files.
    sets = {o: Corpus(o) for o in ORGS}
    all_preds = {o: check_freeze(root / o, c, pilot) for o, c in sets.items()}
    configs = [json.loads((root / org / "config.json").read_text()) for org in ORGS]
    protocols = {cfg.get("protocol") for cfg in configs}
    models = {cfg["model"] for cfg in configs}
    if len(models) != 1 or (model is not None and model not in models):
        raise ValueError("cannot mix models or score a different model")
    if len({cfg["code"] for cfg in configs}) != 1:
        raise ValueError("cannot mix campaign code versions")
    if len(protocols) != 1:
        raise ValueError("cannot mix observation protocols")
    output = OUT / "evaluation" / root.parent.name / root.name
    output.mkdir(parents=True, exist_ok=True)
    combined = defaultdict(list)
    report = dict(
        scope="integration only" if pilot else "full 15000",
        protocol=protocols.pop() or "verbatim",
        model=models.pop(),
        primary_threshold=0.5,
        scenarios={},
    )
    for org, corpus in sets.items():
        base = BUNDLE / org / "person_day_dataset"
        with (base / "person_day_labels.csv").open() as f:
            labels = list(csv.DictReader(f))
        by_id = {x["person_day_id"]: x for x in labels}
        keys = {
            (u, d): k for u, d, k in corpus.con.execute("SELECT user,day,key FROM days")
        }
        if (
            len(labels) != 5000
            or len(by_id) != 5000
            or set(keys.values()) != set(by_id)
            or any(
                by_id[k]["source_run_id"] != corpus.meta["run"]
                or by_id[k]["employee_id"] != u
                for (u, d), k in keys.items()
            )
        ):
            raise ValueError("label alignment error")
        folds = employee_folds(org, corpus.users)
        scores = report["scenarios"][org] = {}
        for name in METHODS:
            rows = []
            for (u, d, m), r in sorted(all_preds[org].items()):
                if m != name:
                    continue
                key = keys[u, d]
                rows.append(
                    dict(
                        key=key,
                        org=org,
                        user=u,
                        day=d,
                        fold=folds[u],
                        **scored_observation(m, r, truth(by_id[key])),
                    )
                )
            scores[name] = dict(fixed=summarize(rows, name, pilot))
            combined[name].extend(rows)
            if not pilot:
                scores[name]["daily_budget"] = daily_budget(rows)
                calibrated = [dict(row) for row in rows]
                scores[name]["thresholds"] = classify(calibrated)
                scores[name]["calibrated"] = summarize(calibrated, name, False)
                combined[name + "_calibrated"].extend(calibrated)
            else:
                calibrated = []
            with (output / f"{org}.{name}.jsonl").open("w") as f:
                for i, r in enumerate(rows):
                    if calibrated:
                        r = dict(
                            r,
                            calibrated_pred=calibrated[i]["pred"],
                            threshold=calibrated[i]["threshold"],
                        )
                    f.write(compact(r) + "\n")
    report["pooled"] = {}
    for name in METHODS:
        report["pooled"][name] = dict(fixed=summarize(combined[name], name, pilot))
        if not pilot:
            report["pooled"][name]["daily_budget"] = daily_budget(combined[name])
            report["pooled"][name]["calibrated"] = summarize(
                combined[name + "_calibrated"], name, False
            )
    write(output / "metrics.json", report)
    print(output, report["pooled"])
    return report


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("mode", choices=["pilot", "formal"])
    p.add_argument("--model", choices=EVALUATORS)
    p.add_argument("--name")
    a = p.parse_args()
    a.name = a.name or default_name(a.model or MODEL)
    if not a.name.isidentifier():
        p.error("invalid run name")
    evaluate(OUT / a.mode / a.name, a.mode == "pilot", a.model)
