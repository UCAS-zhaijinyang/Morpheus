"""Join sealed offline decisions for error analysis. Do not use this file for inference."""

import csv
import json
from collections import Counter
from evaluate import MAIN, METHODS, label_index
from project import RUNS


def main():
    counts = Counter()
    with (MAIN / "daily_comparison.csv").open(
        "w", encoding="utf-8-sig", newline=""
    ) as out:
        writer = None
        for org in RUNS:
            labels, _ = label_index(org)
            groups = {}
            for method in METHODS:
                with (MAIN / f"{org}.{method}.oof.csv").open() as f:
                    groups[method] = {r["key"]: r for r in csv.DictReader(f)}
                assert groups[method].keys() == labels.keys()
            for key, gold in labels.items():
                records = {m: group[key] for m, group in groups.items()}
                assert len({r["fold"] for r in records.values()}) == 1
                assert all(int(r["gold"]) == gold["gold"] for r in records.values())
                a = records["attribution"]
                candidates = json.loads(a["candidates"])
                rank = (
                    candidates.index(gold["author"]) + 1
                    if gold["author"] in candidates
                    else ""
                )
                different = len({r["pred"] for r in records.values()}) > 1
                row = dict(
                    organization=org,
                    person_day_id=key,
                    fold=a["fold"],
                    status=gold["status"],
                    completed=gold["gold"],
                    disagreement=int(different),
                )
                for method, r in records.items():
                    for field in ("score", "threshold", "pred"):
                        row[method + "_" + field] = r[field]
                row.update(
                    editor_candidates=a["candidates"],
                    candidate_count=len(candidates),
                    responsible_rank=rank,
                    exact_path=a["exact_path"],
                )
                if writer is None:
                    writer = csv.DictWriter(out, fieldnames=list(row))
                    writer.writeheader()
                writer.writerow(row)
                counts[org] += 1
                counts["disagreements"] += different
    assert all(counts[o] == 5000 for o in RUNS)
    print(dict(counts))


if __name__ == "__main__":
    main()
