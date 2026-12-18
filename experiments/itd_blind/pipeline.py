"""Paired incident detection counts. Only the Morpheus investigator nominates sources."""

from .public import METHODS

DETECTION_COUNTS = ("days", "positives", "alerts", "hits", "false_alerts", "misses")


def pipeline_counts(decisions):
    """One row per public employee-day. Open references only after predictions freeze."""
    methods = {m: dict.fromkeys(DETECTION_COUNTS, 0) for m in METHODS}
    inv = methods["morpheus"]
    inv.update(
        eligible=0,
        with_nomination=0,
        unique_correct=0,
        top1_hits=0,
        top3_hits=0,
        false_nominations=0,
        unknown_source_alerts=0,
    )
    seen = set()
    for item in decisions:
        key = (item["org"], item["user"], item["day"])
        if key in seen:
            raise ValueError("duplicate day in pipeline evaluation")
        seen.add(key)
        if set(item["methods"]) != set(METHODS):
            raise ValueError("missing method")
        positive = bool(item["gold"])
        author = item.get("author")
        if not positive and author:
            raise ValueError("negative day has reference source")
        for name, counts in methods.items():
            alert = item["methods"][name]["score"] >= 0.50
            counts["days"] += 1
            counts["positives"] += positive
            counts["alerts"] += alert
            counts["hits"] += positive and alert
            counts["false_alerts"] += alert and not positive
            counts["misses"] += positive and not alert
        decision = item["methods"]["morpheus"]
        flagged = decision["score"] >= 0.50
        ranks = [x["employee"] for x in decision["candidates"]] if flagged else []
        inv["eligible"] += bool(author)
        inv["with_nomination"] += bool(ranks)
        inv["unknown_source_alerts"] += positive and not author and flagged
        inv["false_nominations"] += bool(ranks) and (
            not positive or bool(author and author not in ranks)
        )
        if author:
            inv["top1_hits"] += author in ranks[:1]
            inv["top3_hits"] += author in ranks[:3]
            inv["unique_correct"] += ranks == [author]
    for k in (1, 3):
        inv[f"joint_top{k}"] = (
            inv[f"top{k}_hits"] / inv["eligible"] if inv["eligible"] else None
        )
    return dict(
        threshold=0.5,
        attribution="morpheus only",
        source_denominator="all positives with a known employee, including misses and abstentions",
        methods=methods,
    )
