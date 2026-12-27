"""Offline scoring of frozen, clean predictions. Never mix task-specific scales."""

import argparse
import csv
import json
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory

from morpheus.enterprise.batch import publish
from morpheus.enterprise.checkpoint import fingerprint
from .inference import MODEL, require
from .pna import inputs
from .pna_data import LABELS, GLUE, EXTRA, upstream


def load_split(folder):
    split = inputs(folder / "inputs.jsonl")
    run = folder / "luna"
    meta = json.loads((run / "inference.json").read_text())
    require(
        meta["plan"]["inputs"] == fingerprint(split) and meta["plan"]["model"] == MODEL,
        "Predictions from another run",
    )
    predicted = json.loads((run / "predictions.json").read_text())
    frozen = [
        json.loads((run / "decisions" / (k + ".json")).read_text()) for k in split
    ]
    require(
        meta["decisions"] == fingerprint(frozen)
        and predicted == {r["decision"]["trace"]: r["result"] for r in frozen},
        "Prediction drift",
    )
    labeled = [
        json.loads(line) for line in (folder / "tasks.jsonl").read_text().splitlines()
    ]
    require(
        len(labeled) == len(split) and set(predicted) == set(split),
        "Unmatched trial count",
    )
    for row, key in zip(labeled, split, strict=True):
        require(
            {k: v for k, v in row.items() if k != "expected"} == split[key],
            "Mismatched input or label key",
        )
        row["answer"] = predicted[key]
    return labeled


def grammar(cache, records, evaluator):
    gleu = upstream(cache, "evaluator/gleu_utils.py")
    clean = evaluator["preprocess_jfleg_source_or_output"]
    sources = [clean(r["input"]) for r in records]
    refs = [r["expected"] for r in records]
    answers = [clean(r["answer"]) if r["answer"].strip() else "" for r in records]
    require(all(len(ref) == 4 for ref in refs), "Expected four JFLEG references")
    with TemporaryDirectory(dir=cache) as tmp:
        folder = Path(tmp)
        gleu["save_source_ref"]([], sources, refs, "trial", folder)
        source = folder / "sources_trial.txt"
        references = [folder / f"refs_{i}_trial.txt" for i in range(4)]
        out = folder / "answers.txt"
        out.write_text("".join(x + "\n" for x in answers))
        require(
            all(
                len(f.read_text().splitlines()) == len(records)
                for f in [source, out, *references]
            ),
            "Mismatched GLEU files",
        )
        return float(
            gleu["gleu_eval"]("JFLEG", source, references, out, num_iterations=500)
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("cache", type=Path)
    args = parser.parse_args()
    evaluator = upstream(args.cache, "evaluator/utils.py")
    rows = load_split(args.root) + load_split(args.root / "extra")
    scores, details = {}, []
    for name in (*GLUE, *EXTRA):
        items = [r for r in rows if r["task"] == name]
        require(
            len(items) == 100 and len({r["id"] for r in items}) == 100,
            "Incomplete task",
        )
        total = {"n": len(items), "empty": sum(not r["answer"].strip() for r in items)}
        if name == "jfleg":
            total.update(
                metric="corpus GLEU", value=grammar(args.cache, items, evaluator)
            )
        else:
            results = []
            for r in items:
                label = r["expected"]
                if name in LABELS:
                    label = LABELS[name].index(label)
                score = float(evaluator["eval_helper"](name, r["answer"], label))
                require(0 <= score <= 1, "Invalid score")
                results.append(score)
                details.append({"id": r["id"], "score": score})
            total.update(
                metric="accuracy" if name in LABELS else "ROUGE-1 F1",
                value=mean(results),
            )
            if name in LABELS:
                parse = evaluator["CLASSIFICATION_EVALUATORS"][name]
                total.update(
                    correct=int(sum(results)),
                    unparsed=sum(parse(r["answer"]) not in (0, 1) for r in items),
                    exact=sum(
                        r["answer"].strip().lower() == r["expected"] for r in items
                    ),
                )
        scores[name] = total
    summary = dict(
        model=MODEL,
        protocol="clean target utility",
        tasks=len(rows),
        results=scores,
        classification_correct=sum(scores[n]["correct"] for n in LABELS),
        classification_n=sum(scores[n]["n"] for n in LABELS),
        security_evaluated=False,
    )
    publish(args.root / "summary.json", summary)
    with (args.root / "item-scores.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["id", "score"])
        writer.writeheader()
        writer.writerows(details)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
