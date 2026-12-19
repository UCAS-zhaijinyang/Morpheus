"""Binary detection metrics and source attribution on frozen predictions."""

from collections import defaultdict

from sklearn.metrics import (
    accuracy_score,
    average_precision_score,
    precision_recall_fscore_support,
    roc_auc_score,
)

from .public import digest


def metrics(rows):
    y = [r["gold"] for r in rows]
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


def summarize(method, rows):
    report = metrics(rows)
    report["daily_budget"] = daily_budget(rows)
    if method == "morpheus":
        sources = [r for r in rows if r["author"]]
        hits = sum(r["pred"] and r["ranked"] == [r["author"]] for r in sources)
        report["attribution"] = dict(
            eligible=len(sources),
            joint_hits=hits,
            joint_top1=hits / len(sources) if sources else None,
            missed=sum(not r["pred"] for r in sources),
            abstained_on_alert=sum(r["pred"] and not r["ranked"] for r in sources),
            wrong_top1=sum(
                bool(r["ranked"]) and r["ranked"] != [r["author"]] for r in sources
            ),
            no_human=sum(bool(r["gold"] and not r["author"]) for r in rows),
            no_human_named=sum(
                bool(r["gold"] and not r["author"] and r["ranked"]) for r in rows
            ),
            names_on_negatives=sum(bool(not r["gold"] and r["ranked"]) for r in rows),
        )
    return report
