"""Audit visible competing writers and independent action coverage without any labels."""

from collections import Counter, deque
import json
import os
from pathlib import Path

from .behavior import BehaviorInvestigation, PROTOCOL
from .behavior_audit import _groups
from .dataset import Corpus, DATASET, OUT
from .observability import index_edits
from .public import ORGS, WINDOW, file_hash, write
from .run import code_hash


def inspect_group(inv, group):
    keys = {(group["ref"], edit) for edit in group["edits"]}
    shown = {a for a, k in inv.keys.items() if k in keys}
    included = {inv.keys[a] for a in shown}
    if not keys <= inv.links.keys():
        raise ValueError("unlinked public edit")
    writers = {
        inv.cards[alias]["employee"]
        for alias in shown
        if any(f["corroborates"] for f in inv.facts[alias].values())
    }
    return Counter(
        groups=1,
        groups_fully_displayed=int(keys == included),
        groups_with_other_task=int(any(inv.facts[alias] for alias in shown)),
        groups_all_with_other_task=int(
            keys == included and all(inv.facts[a] for a in shown)
        ),
        groups_with_independent_action=int(bool(writers)),
        groups_with_one_supported_writer=int(len(writers) == 1 and keys == included),
        groups_with_competing_actions=int(len(writers) > 1),
    )


def scan(db):
    edits = [json.loads(s) for (s,) in db.con.execute("SELECT content FROM edits")]
    index = index_edits(edits)
    all_groups, applied = Counter(), Counter()
    days = 0
    for user in db.users:
        window = deque(maxlen=WINDOW)
        for number, (payload,) in enumerate(
            db.con.execute(
                "SELECT payload FROM days WHERE user=? ORDER BY day", (user,)
            )
        ):
            day = db.attach(json.loads(payload))
            if (day["user"], day["day"]) != (user, number):
                raise ValueError("non-contiguous public days")
            window.append(day)
            days += 1
            groups = [g for task in day["tasks"] for g in _groups(day, task, index)]
            if not groups:
                continue
            inv = BehaviorInvestigation(db, list(window))
            for group in groups:
                stats = inspect_group(inv, group)
                all_groups.update(stats)
                if group["applied"]:
                    applied.update(stats)
    if days != db.meta["counts"]["days"]:
        raise ValueError("incomplete scan")
    return dict(
        public_sha256=db.meta["database"],
        days=days,
        all_groups=dict(all_groups),
        applied=dict(applied),
    )


def main():
    os.umask(0o077)
    folder = OUT / PROTOCOL
    baseline = folder / "ambiguity.json"
    public = json.loads(baseline.read_text())
    if (
        public["dataset"] != DATASET
        or public["provider_calls"] != 0
        or public["implementation"]
        != file_hash(Path(__file__).with_name("behavior_audit.py"))
    ):
        raise ValueError("wrong ambiguity audit")
    report = dict(
        dataset=DATASET,
        protocol=PROTOCOL,
        code=code_hash(),
        implementation=file_hash(Path(__file__)),
        provider_calls=0,
        ambiguity_sha256=file_hash(baseline),
        scenarios={},
        scope="Only the behavior summaries delivered in the first incident request. No evaluation targets or predictions.",
        support="An independently requested and executed matching action in the bounded public excerpts. It neither proves misconduct nor resolves causal authorship.",
    )
    for org in ORGS:
        db = Corpus(org)
        try:
            result = scan(db)
        finally:
            db.con.close()
        ref = public["scenarios"][org]
        if (
            result["public_sha256"] != ref["public_sha256"]
            or result["all_groups"]["groups"] != ref["counts"]["groups"]
            or result["applied"]["groups"] != ref["counts"]["applied"]
        ):
            raise ValueError("different public groups")
        report["scenarios"][org] = result
        print(org, result, flush=True)
    write(folder / "coverage.json", report)


if __name__ == "__main__":
    main()
