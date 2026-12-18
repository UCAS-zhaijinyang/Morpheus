"""Refresh the self-contained Chinese case viewer with validated public evidence."""

import argparse
from pathlib import Path
import sys

from .operations_agent import OperationsInvestigation
from .operations_blind import observations
from .operations_generate import BASE, offline
from .operations_report import read
from .public import HERE, ORGS, SECRET, compact, file_hash

TEMPLATE = HERE.parents[1] / "docs/experiment_editor_operations_2026-12-18.html"
START = '<script id="bundle" type="application/json">'
END = "</script>"


def dataset(root):
    report = read(root / "validated-report.json")
    release = root / "verification/public"
    exhibits = {}
    for org in ORGS:
        record = report["records"][org]
        if record["hashes"]["public"] != file_hash(release / f"{org}.jsonl"):
            raise ValueError("the public example changed after validation")
        example = record["example"]
        target = example["consumer"]
        for window, index in observations(release, org):
            day = window[-1]
            if target["user"] != day["user"] or target["date"] != day["date"]:
                continue
            if target["task"] != day["tasks"][target["task"]["task"] - 1]:
                raise ValueError("public example mismatch")
            investigator = OperationsInvestigation(index, window)
            exhibits[org] = dict(
                public_day=day,
                account=investigator.account,
                editors=investigator.observations()["editors"],
                original=example["original"],
                another=example["another"],
                read=example["read"],
                references=example["references"],
                task=target["task"]["task"],
                matches=example["same_value_edits"],
            )
            break
        if org not in exhibits:
            raise ValueError("missing public example")
    checks = report["checks"]
    return dict(
        cases=exhibits,
        scenes=checks["scenes"],
        overall=checks["overall"],
        monitors=report["monitors"],
    )


def render(template, data):
    before, body = template.split(START)
    _, after = body.split(END, 1)
    payload = (
        compact(data)
        .replace("<", r"\u003c")
        .replace(">", r"\u003e")
        .replace("&", r"\u0026")
    )
    if SECRET.search(payload):
        raise ValueError("private credential in public exhibit")
    return before + START + payload + END + after


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=BASE)
    parser.add_argument("--output", type=Path, default=TEMPLATE)
    args = parser.parse_args()
    sys.addaudithook(offline)
    args.output.write_text(render(TEMPLATE.read_text(), dataset(args.root)))
