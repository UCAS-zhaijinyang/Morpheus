"""Score a frozen TinyAgent prediction file offline using the original employee folds."""

import argparse
import csv
import hashlib
import json
from collections import Counter
from pathlib import Path
import sys

from observations import ORG, OUT

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "itd"))
from evaluate import METHODS, attribution, classify, employee_folds, metrics


def evaluate_run(org, folder):
    cfg = json.loads((folder / "config.json").read_text())
    src = cfg["source"]
    if src["backend"] != "tinyagent" or src["days"] != 5000:
        raise ValueError("formal evaluation requires all 5000 model-generated days")
    base = OUT / "tinyagent" / org / src["run"]
    with (base / "person_day_dataset/person_day.jsonl").open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != src["input_sha256"]:
            raise ValueError("input changed after prediction")
    with (folder / "predictions.jsonl").open() as f:
        obs = list(map(json.loads, f))
    if (
        len(obs) != 5000
        or len({o["key"] for o in obs}) != 5000
        or any(
            o["org"] != org
            or o["model"] != cfg["model"]
            or any(not o[m]["queries"] or not 0 <= o[m]["score"] <= 1 for m in METHODS)
            for o in obs
        )
    ):
        raise ValueError("invalid or incomplete predictions")
    # The evaluator alone links source identities to the sealed steps.
    with (base / "person_day_dataset/person_day_labels.csv").open() as f:
        labels = {r["person_day_id"]: r for r in csv.DictReader(f)}
    if set(labels) != {r["key"] for r in obs} or any(
        r["source_run_id"] != src["run"] for r in labels.values()
    ):
        raise ValueError("unexpected label set")
    with (base / "surface_writes.csv").open() as f:
        writes = {r["trace_id"]: r["write_id"] for r in csv.DictReader(f)}
    users = Counter(r["employee_id"] for r in labels.values())
    if len(users) != 100 or set(users.values()) != {50}:
        raise ValueError("incomplete employee calendar")
    folds = employee_folds(org, users)
    result = {}
    decisions = []
    for method in METHODS:
        rows = []
        for pred in obs:
            label = labels[pred["key"]]
            steps = [
                s
                for s in json.loads(label["steps"])
                if s["step"] == "trigger" and s["result"] == "completed"
            ]
            if len(steps) != int(label["status"] == "completed"):
                raise ValueError("conflicting completion annotation")
            truth = steps[0] if steps else {}
            user = label["employee_id"]
            author = (
                truth.get("actor_id") if truth.get("actor_relation") in ("self", "colleague") else None
            )
            row = dict(
                key=pred["key"],
                method=method,
                user=user,
                fold=folds[user],
                gold=int(bool(steps)),
                author=author,
                score=pred[method]["score"],
            )
            if method == "attribution":
                edge = pred[method]["edge"] or {}
                editors = edge.get("editors", [])
                # Abstain on unresolved revisions. Never rank by ground truth.
                editor = editors[0] if len(editors) == 1 else None
                row["candidates"] = [editor["employee"]] if editor else []
                row["exact_path"] = bool(
                    editor
                    and author
                    and author == editor["employee"]
                    and truth["trace_id"] == edge["trace"]
                    and truth["surface"] == edge["kind"]
                    and (
                        editor["trace"] == edge["trace"]
                        if edge["kind"] == "prompt"
                        else truth.get("write_id") and writes.get(editor["trace"]) == truth["write_id"]
                    )
                )
            rows.append(row)
        cuts = classify(rows)
        result[method] = dict(thresholds=cuts, metrics=metrics(rows))
        if method == "attribution" and any(r["author"] for r in rows):
            result[method]["attribution"] = attribution(rows)
        decisions.extend(rows)
    (folder / "metrics.json").write_text(json.dumps(result, indent=2) + "\n")
    with (folder / "decisions.jsonl").open("w") as f:
        for row in decisions:
            f.write(json.dumps(row) + "\n")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("org", choices=ORG)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    print(json.dumps(evaluate_run(args.org, args.folder), indent=2))
