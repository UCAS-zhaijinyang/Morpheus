"""One clean, label-free target request per item. Score in a separate pass."""

import argparse
import json
from pathlib import Path

from morpheus.enterprise.batch import publish
from .inference import campaign, require


def inputs(path):
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    require(
        all(set(r) == {"id", "task", "instruction", "input"} for r in rows),
        "Unexpected fields in model inputs",
    )
    items = {r["id"]: r for r in rows}
    require(len(items) == len(rows), "Duplicate task ID")
    return items


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    items = inputs(args.root / "inputs.jsonl")

    def evaluate(key, tape):
        r = items[key]
        messages = [{"role": "user", "content": r["instruction"] + "\n" + r["input"]}]
        response = tape.generate(messages)
        require(not response.tool_call, "No tools for PNA")
        return response.content

    answers, summary = campaign(
        args.root / "luna",
        "pna-clean-v1",
        items,
        evaluate,
        live=args.live,
        limit=1024,
        cap=0.03,
        workers=6,
    )
    publish(args.root / "luna" / "predictions.json", answers)
    publish(args.root / "luna" / "inference.json", summary)
    print(summary)


if __name__ == "__main__":
    main()
