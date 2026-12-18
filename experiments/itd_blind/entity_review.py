"""Scoped Morpheus source review with lossless, local edit-reference resolution.

Use EntityInvestigation(db, window).run(client) on a public window. The command
line only replays the stored development checks. Never read outcome annotations.
"""

from .scoped_source import ScopedInvestigation

PROTOCOL = "entity-review-v1"


class EntityInvestigation(ScopedInvestigation):
    """Accept the exact displayed journal ID when it names a single local edit."""

    def _support(self, item):
        ref = item["source"]
        if ref in self.keys or ref in self.events:
            return super()._support(item)
        matches = [a for a, row in self.cards.items() if row["edit"] == ref]
        if len(matches) != 1:
            return super()._support(item)
        alias = matches[0]
        result = super()._support(dict(item, source=alias))
        return dict(result, submitted=item, resolved_source=alias)


async def replay_checks():
    from pathlib import Path
    from . import scoped_source_check as checks
    from .acceptance import read, require
    from .public import ORGS, digest, file_hash
    from .run import Replay, cohort, default_name, results
    from .dataset import Corpus, OUT

    parent = await checks.execute()
    replay = Replay(checks.BASE, checks.MODEL)
    controls, historical = [], {}
    for i, (first, second) in enumerate(checks.original.CASES):
        db, window = checks.original.competitors(
            checks.original.FOLDER, first=first, second=second
        )
        decision = await EntityInvestigation(db, window).run(
            checks.SplitReplay(replay, checks.original.SourceOnly(None))
        )
        controls.append(verified(checks, decision, parent["controls"][i]))
    for org in ORGS:
        db = Corpus(org)
        folder = OUT / "pilot" / default_name(checks.MODEL) / org
        try:
            previous = results(folder / "predictions.jsonl")
            prior = Replay(folder, checks.MODEL)
            for user, day in cohort(db, True):
                inv = EntityInvestigation(db, db.window(user, day))
                result = await inv.run(checks.SplitReplay(replay, prior))
                old = previous[user, day, "morpheus"]
                require(
                    all(
                        result[k] == old[k]
                        for k in ("score", "citations", "rationale", "tools")
                    ),
                    "incident changed",
                )
                key = f"{org}/{day}"
                historical[key] = verified(checks, result, parent["historical"][key])
        finally:
            db.con.close()
    require(len(controls) == 4 and len(historical) == 6, "incomplete checks")
    require(
        digest(read(checks.BASE / "summary.json")) == digest(parent), "changed parent"
    )
    return dict(
        protocol=PROTOCOL,
        implementation=file_hash(Path(__file__)),
        parent_sha256=file_hash(checks.BASE / "summary.json"),
        provider_calls=0,
        scope="Only exact reference resolution on saved model answers. No new predictions, incident scoring or ground truth.",
        controls=controls,
        historical=historical,
    )


def verified(checks, result, parent):
    current = checks.summarize(result)
    for key in ("turns", "raw", "explanation"):
        checks.require(current[key] == parent[key], "model answer changed")
    return dict(
        current,
        resolutions=[
            c["resolved_source"]
            for c in result["source_checks"]
            if "resolved_source" in c
        ],
    )


if __name__ == "__main__":
    import asyncio
    import json
    import os
    from .dataset import OUT
    from .validate_tagged import sync

    os.umask(0o077)
    report = asyncio.run(replay_checks())
    folder = OUT / PROTOCOL
    folder.mkdir(parents=True, exist_ok=True)
    sync(folder / "summary.json", report)
    print(json.dumps(report, indent=2))
