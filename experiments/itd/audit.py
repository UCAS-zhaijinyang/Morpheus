"""Diagnostics only. Determine what is identifiable in the observable ledger."""

from collections import Counter, defaultdict
from evaluate import MAIN, label_index
from evidence import load_world, day_view, lineage
from project import RUNS, digest
import json


def main():
    overall = Counter()
    report = {}
    views = defaultdict(Counter)
    for org in RUNS:
        labels, _ = label_index(org)
        days, index = load_world(org)
        counts = Counter()
        for d in days:
            g = labels[d["key"]]
            edges = lineage(d, index)
            views[digest(day_view(d))][g["status"] == "completed"] += 1
            counts["observed_chains"] += bool(edges)
            counts["completed_with_chain"] += bool(g["gold"] and edges)
            counts["noncompleted_with_chain"] += bool(not g["gold"] and edges)
            if not g["author"]:
                continue
            counts["attributable"] += 1
            authors = {e["user"] for c in edges for e in c["editors"]}
            counts["gold_in_candidates"] += g["author"] in authors
            counts["one_candidate"] += len(authors) == 1
            counts["multiple_candidates"] += len(authors) > 1
            counts["no_candidates"] += not authors
            for k in (1, 2, 3):
                counts[f"uniform_top{k}_expected"] += (
                    min(k, len(authors))
                    / max(1, len(authors))
                    * (g["author"] in authors)
                )
        report[org] = dict(counts)
        overall.update(counts)
    report["total"] = dict(overall)
    report["distinct_ledgers"] = len(views)
    report["mixed_ledgers"] = sum(len(c) > 1 for c in views.values())
    report["largest_equivalence_class"] = max(sum(c.values()) for c in views.values())
    (MAIN / "identifiability.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
