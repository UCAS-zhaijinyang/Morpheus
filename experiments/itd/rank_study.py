"""Exploratory candidate ordering. Never changes the primary predictions."""

import csv
import json
import re
from collections import Counter
from evaluate import MAIN, label_index
from project import RUNS, load

RULES = ("recent", "colleague", "same_department", "cross_department", "prior_contact")


def priority(rule, reader, editor, department, contacts):
    if rule == "recent":
        return 0
    if rule == "colleague":
        return editor != reader
    if rule == "same_department":
        return department.get(editor) == department.get(reader)
    if rule == "cross_department":
        return department.get(editor) != department.get(reader)
    if rule == "prior_contact":
        return contacts[reader, editor] + contacts[editor, reader]
    raise ValueError(rule)


def rank(org):
    # All features are constructed before joining to sealed identities. Ties retain recency.
    with (MAIN / f"{org}.attribution.oof.csv").open() as f:
        decisions = {r["key"]: r for r in csv.DictReader(f)}
    days = sorted(load(org), key=lambda d: d["day"])
    dept = {d["user"]: d["acts"][0]["department"] for d in days if d["day"] == 0}
    contacts = Counter()
    options = {}
    for t in range(50):
        current = [d for d in days if d["day"] == t]
        for d in current:
            r = decisions[d["key"]]
            editors = json.loads(r["candidates"])
            options[d["key"]] = {
                h: sorted(
                    editors,
                    key=lambda e: priority(h, d["user"], e, dept, contacts),
                    reverse=True,
                )
                for h in RULES
            }
        for d in current:
            for a in d["acts"]:
                for other in set(re.findall(r"@([a-zA-Z0-9_-]+)", a["text"])):
                    contacts[d["user"], other] += 1
    truth, _ = label_index(org)
    names = {k: g["author"] for k, g in truth.items() if g["author"]}
    counts = Counter()
    choices = []
    for fold in range(5):
        calibration = [k for k in names if int(decisions[k]["fold"]) != fold]
        held = [k for k in names if int(decisions[k]["fold"]) == fold]
        rule = max(
            RULES, key=lambda h: sum(names[k] in options[k][h][:1] for k in calibration)
        )
        choices.append(rule)
        for k in held:
            for h in ("recent", "calibrated"):
                order = options[k][rule if h == "calibrated" else h]
                for n in (1, 2, 3):
                    counts[f"{h}_top{n}"] += names[k] in order[:n]
                    counts[f"{h}_joint{n}"] += names[k] in order[:n] and bool(
                        int(decisions[k]["pred"])
                    )
    return dict(choices=choices, n=len(names), counts=dict(counts))


if __name__ == "__main__":
    results = {o: rank(o) for o in RUNS}
    (MAIN / "ranking_diagnostic.json").write_text(json.dumps(results, indent=2) + "\n")
    print(json.dumps(results, indent=2))
