"""Join fixed fold decisions for local comparison, then publish non-identifying aggregates."""

import csv
import json
from collections import Counter
from detect import RUNS, TARGET, METHODS, OUT, groups


def main():
    report = json.loads((TARGET / "metrics.json").read_text())
    report["audit_only"] = json.loads((TARGET / "audit_only.json").read_text())
    report["published_dataset"] = json.loads((OUT / "bundle_checks.json").read_text())
    rows = []
    counts = Counter()
    for org in RUNS:
        scores = {}
        for method in METHODS:
            with (TARGET / f"{org}.{method}.oof.csv").open() as f:
                scores[method] = {r["key"]: r for r in csv.DictReader(f)}
        for group in groups(org).values():
            for day in group:
                key = day["key"]
                a = scores["attribution"][key]
                r = dict(org=org, day=key, fold=a["fold"], gold=int(a["gold"]), status=a["status"])
                for m in METHODS:
                    p = scores[m][key]
                    assert all(p[k] == a[k] for k in ("fold", "gold", "status", "user"))
                    r.update({m + "_" + k: p[k] for k in ("score", "threshold", "pred")})
                r.update(
                    source_candidates=a["ranked"],
                    ambiguous=a["ambiguous"],
                    source_if_unique=a["unique_employee"],
                    joint_correct=int(a["pred"]) and int(a["exact_path"] == "True"),
                )
                rows.append(r)
                counts["chain_true_positive" if r["gold"] else "chain_false_positive"] += bool(
                    day["edges"]
                )
    if len(rows) != 15000 or len({(r["org"], r["day"]) for r in rows}) != 15000:
        raise ValueError("incorrect coverage")
    for org in (*RUNS, "total"):
        selected = [r for r in rows if org == "total" or r["org"] == org]
        for m in METHODS:
            vals = report[org][m]
            tp = sum(r["gold"] * int(r[m + "_pred"]) for r in selected)
            fp = sum((1 - r["gold"]) * int(r[m + "_pred"]) for r in selected)
            fn = sum(r["gold"] for r in selected) - tp
            if abs(vals["f1"] - 2 * tp / (2 * tp + fp + fn)) > 1e-10:
                raise ValueError("metric mismatch")
            vals.update(detected_completions=tp, missed=fn, false_alarms=fp)
        assert (
            sum(r["joint_correct"] for r in selected)
            == report[org]["sources"]["counts"]["unique_path_joint"]
        )
    with (TARGET / "daily_comparison.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    report["public_chain_rule"] = counts
    (TARGET / "migrated_itd_report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(len(rows), counts)


if __name__ == "__main__":
    main()
