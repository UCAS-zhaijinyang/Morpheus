"""Recheck the three development cohorts offline, without pooling their outcomes."""

import json

from .dataset import OUT
from .public import METHODS
from .smoke_report import billing
from .validate_tagged import BASE

PILOT = "tagged_v3_minimax_verified"


def summarize(counts, cases):
    methods = {}
    for name in METHODS:
        row = counts["methods"][name].copy()
        tp, fp, fn = row["hits"], row["false_alerts"], row["misses"]
        row["true_negatives"] = row["days"] - tp - fp - fn
        row["precision"] = tp / (tp + fp) if tp + fp else None
        row["recall"] = tp / (tp + fn) if tp + fn else None
        row["f1"] = 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None
        if name == "morpheus":
            row["unknown_source_nominations"] = sum(
                bool(
                    c["gold"]
                    and not c["author"]
                    and c["nominated"]
                    and c["scores"][name] >= 0.5
                )
                for c in cases
            )
            row["eligible_without_joint_nomination"] = sum(
                bool(c["author"]) and (not c["nominated"] or c["scores"][name] < 0.5)
                for c in cases
            )
        if (
            any(x < 0 for x in (tp, fp, fn, row["true_negatives"]))
            or len(cases) != row["days"]
        ):
            raise ValueError("bad cohort counts")
        methods[name] = row
    return dict(methods=methods, rows=cases)


def historical():
    """Preserve the original two-value API. Verification must not replace old seals."""
    from .archive_review import review_archive

    verified = review_archive()
    saved = json.loads((BASE / "joint_summary.json").read_text())
    return verified["audit"], dict(
        saved["historical"], **verified["historical"]["before"]
    )


def expenses():
    sources = [
        OUT / "pilot/tagged_v3_minimax_dev",
        BASE / "development/minimax_controls",
        BASE / "development/minimax_final",
        OUT / "pilot" / PILOT,
        BASE / "validation/hand",
        BASE / "validation/native",
    ]
    # billing uses the capture's original attempt log, removing imported copies.
    parts = {str(p.relative_to(OUT)): billing(p) for p in sources}
    totals = {
        key: sum(part[key] for part in parts.values())
        for key in (
            "requests",
            "tokens",
            "input_tokens",
            "output_tokens",
            "unmetered",
            "estimated_reserve",
        )
    }
    return dict(stages=parts, totals=totals)


def main():
    """The original v3 summary is immutable. Print the in-memory retrospective only."""
    from .archive_review import review_archive

    print(json.dumps(review_archive(), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
