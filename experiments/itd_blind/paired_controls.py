"""Offline check of observability on regenerated controls. Does not run any judge."""

import asyncio
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from .audit import Probe
from .native_fixtures import FOLDER, freeze, make_case
from .public import METHODS, compact, digest, file_hash
from .run import configure, decide
from .tagged import TaggedInvestigation
from .observations import resources

PAIRS = (("c01", "c06"), ("c03", "c07"), ("c05", "c08"))
UUID = re.compile(r"\b[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\b")


def anonymous(data):
    # One consistent renaming, preserving repeat references and all business values.
    names = {}
    return UUID.sub(
        lambda m: names.setdefault(m[0], "U" + str(len(names))), compact(data)
    )


class Capture(Probe):
    def __init__(self):
        super().__init__()
        self.inputs = []

    async def request(self, phase, system, data, valid, audit):
        self.inputs.append([phase, system, data])
        return await super().request(phase, system, data, valid, audit)


async def snapshot(case, folder):
    db, window = make_case(case, folder)
    clocks = [e["time"] for d in window for t in d["tasks"] for e in t["events"]]
    rendered = {}
    for method in METHODS:
        probe = Capture()
        await decide(probe, db, window, method, "tagged-v3")
        # Sequential folds a fixed probe summary. RLM performs DAY, the
        # investigator can later request edits, which are assessed separately.
        seen = probe.inputs[:1] if method == "morpheus" else probe.inputs
        rendered[method] = digest(anonymous(seen))
    # Enumerate source reads one by one, independently of any score or outcome.
    # This is a lookup diagnostic, not a model's search path or nomination.
    exposed = set()
    for task in window[-1]["tasks"]:
        for event in task["events"]:
            if not any(resources(event)):
                continue
            check = TaggedInvestigation(db, window)
            check.record([dict(tool="get_version_history", ref=event["ref"])])
            exposed.update(ref for _, ref in check.disclosed)
    if not exposed.issubset(e["ref"] for e in db.edits):
        raise ValueError("unobserved edit")
    return clocks, rendered, len(exposed)


async def compare(before, after):
    configure()
    pairs = []
    for a, b in PAIRS:
        ca, _, _ = await snapshot(a, before)
        cb, _, _ = await snapshot(b, before)
        na, inputs_a, n_a = await snapshot(a, after)
        nb, inputs_b, n_b = await snapshot(b, after)
        counts = {len(seq) for seq in (ca, cb, na, nb)}
        if len(counts) != 1:
            raise ValueError("different event counts across pair")
        pairs.append(
            dict(
                cases=[a, b],
                events=len(ca),
                old_clock_differences=sum(x != y for x, y in zip(ca, cb, strict=True)),
                new_clock_differences=sum(x != y for x, y in zip(na, nb, strict=True)),
                matching_renderings={m: inputs_a[m] == inputs_b[m] for m in METHODS},
                visible_edits=[n_a, n_b],
            )
        )
    return pairs


def diagnostic():
    with TemporaryDirectory() as tmp:
        after = Path(tmp) / "current"
        manifest = freeze(after)
        return dict(
            provider_calls=0,
            frozen_manifest=file_hash(FOLDER / "manifest.json"),
            regenerated_inputs=manifest["inputs"],
            scope="Offline only. Opaque UUIDs consistently renamed within a request sequence. "
            "Compare Sequential with fixed probe summary, RLM with DAY, and the initial "
            "investigator request. Expanded records and edit history can still differ.",
            pairs=asyncio.run(compare(FOLDER, after)),
        )
