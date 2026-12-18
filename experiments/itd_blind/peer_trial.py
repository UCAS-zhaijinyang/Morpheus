"""Verify the frozen peer-v5 development capture without new model calls."""

import argparse

from .acceptance import require
from .archived_peer import (
    BASE as BASE,
    CODE,
    LIMIT,
    MODEL,
    ROOT as ROOT,
    SCRIPTS,
    replay_peer,
    replay_records,
)
from .audit import FORBIDDEN
from .dataset import Corpus
from .peer import PROTOCOL, PeerInvestigation
from .peer_fixtures import CASE_IDS, FOLDER, make_case
from .public import ORGS, SECRET, compact, digest, file_hash
from .run import cohort


def inputs(stack):
    items = {}
    for case in CASE_IDS:
        items[case] = make_case(case, FOLDER)
    for org in ORGS:
        db = Corpus(org)
        stack.callback(db.con.close)
        for user, day in cohort(db, True):
            items[f"{org}/{day}"] = (db, db.window(user, day))
    require(len(items) == 14, "unexpected pilot coverage")
    return items


def plan(items):
    specs = {}
    for key, (db, w) in items.items():
        inv = PeerInvestigation(db, w)
        system, data = inv.messages()
        text = compact(data)
        require(
            not FORBIDDEN.search(text) and not SECRET.search(text), "unsafe preview"
        )
        specs[key] = dict(
            view=digest(w), first_input=digest([system, data]), source=digest(db.meta)
        )
    return dict(
        protocol=PROTOCOL,
        code=CODE,
        trial=file_hash(SCRIPTS / "peer_trial.py"),
        scope="Eight regenerated controls and six historical days. No pooling or model selection.",
        inputs=specs,
        fixture_manifest=file_hash(FOLDER / "manifest.json"),
        model=MODEL,
        effort="low",
        temperature=0,
        threshold=0.5,
        new_method="morpheus",
        mole="Replay unchanged v4 requests offline only.",
        token_cap=LIMIT,
    )


async def collect(items, live=False, parallel=1):
    """Compatibility for older report callers. The archived trial is immutable."""
    require(not live, "peer-v5 is read-only")
    return await replay_records(items)


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    result = replay_peer()
    print(PROTOCOL, result["count"], "verified offline")


if __name__ == "__main__":
    main()
