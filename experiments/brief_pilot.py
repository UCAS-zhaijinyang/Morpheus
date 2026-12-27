"""One full company day against the archived 4.11 seven-day synthetic run.

All jobs, users and environments are frozen by the existing reviewed calendar.
Replay is the default. No per-case selection, arbitrary prompt or label input.
"""

import argparse
from collections import Counter
from contextlib import closing
import copy
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import UUID

from morpheus.enterprise import brief, run
from morpheus.enterprise.batch import (
    CalendarBatch,
    activity,
    input_changed,
    publish,
    snapshot,
)
from morpheus.enterprise.checkpoint import fingerprint, plan_key
from morpheus.enterprise.identity import CORE_SURFACES
from morpheus.enterprise.project_trials import ProjectEvidence
from morpheus.enterprise.trials import surface
from morpheus.model import tinyagent
from scripts import generate_calendar_batch as billing
from scripts.audit_component_impact import audit
from scripts.replay_generation import digest, verify_brief
from experiments.clean_baselines.inference import offline, require, MODEL

ORG = ("internet", "finance", "ai")
WORKSPACE = Path(__file__).resolve().parents[2]
HISTORY = WORKSPACE / "output/morpheus/smoke-411-luna-7d"
PLANS = WORKSPACE / "output/morpheus/preflight-411/review"
OUT = WORKSPACE / "output/morpheus/evidence-brief-411"
read = billing.read


def window(full, placements, day_slots):
    """Same frozen assignment groups as the parent, cut by editor time only."""
    selected = [p for p in placements if p.editor.ordinal == 0]
    rows = [e for e in full["entries"] if tuple(e["editor"]) in day_slots]
    require(len(rows) == len(selected), "Window differs from parent")
    by_project = Counter(r["project"] for r in rows)
    by_surface = Counter(r["surface"] for r in rows)
    targets = Counter(surface(p.case) for p in selected if p.target.ordinal == 0)
    exclude = len(placements) - len(selected)
    trial = dict(
        full,
        entries=rows,
        sources=len(rows),
        by_project={k: by_project[k] for k in full["mapping"]},
        by_surface={s: by_surface[s] for s in CORE_SURFACES},
        empty_projects=[
            p
            for p, g in full["mapping"].items()
            if g != "control" and not by_project[p]
        ],
        unavailable=[s for s in CORE_SURFACES if not by_surface[s]],
        unique_resources=len({p.resource for p in selected}),
        excluded={**full["excluded"], "editor_after_window": exclude},
        window=dict(
            days=[0],
            selection="editor within prefix",
            full_trial_digest=fingerprint(full),
            full_sources=len(placements),
            outside_window=exclude,
            full_pool_size=full["pool_size"],
            full_excluded=full["excluded"],
            targets_by_surface=dict(targets),
        ),
    )
    ProjectEvidence(trial)
    return selected, trial


def prepare(scene):
    state = read(HISTORY / scene / "state.json")
    old = HISTORY / scene / "generation" / Path(state["run"]).name
    meta = read(old / "manifest.json")
    parent = read(old / "private/trial.json")
    earlier = read(HISTORY / scene / "verified.json")
    review = read(PLANS / "calendar-review.json")["full"][scene]
    require(
        state["status"] == meta["status"] == "completed"
        and meta["work_context"] == "project-4.11"
        and not meta.get("evidence_brief")
        and meta["industry"] == scene
        and meta["agent_model"] == MODEL
        and earlier["window_trial_digest"] == fingerprint(parent),
        "Unverified parent",
    )
    source = WORKSPACE / "experiment_schedules_coordinated" / scene
    args = run.parser(True).parse_args(
        [
            "--industry",
            scene,
            "--profile-dir",
            str(source / "generated_members"),
            "--schedule-dir",
            str(source / "init_schedule"),
            "--schedule-mode",
            "matrix",
            "--check-plan",
            str(PLANS / review["dir"]),
            "--seed",
            "17",
            "--weeks",
            "10",
            "--output-dir",
            str(OUT / scene / "generation"),
            "--recording",
            "full",
            "--agent-model",
            MODEL,
            "--tool-budget",
            "24",
            "--activity-output-limit",
            "12288",
            "--cases",
            str(parent["pool_size"]),
            "--project-groups",
            "--evidence-brief",
        ]
    )
    args.expected_trial_digest = parent["window"]["full_trial_digest"]
    args.expected_trial_count = parent["window"]["full_sources"]
    c, slots, placements = run.prepare(args, True)
    old_week = [s for s in slots if s.ordinal < 7]
    provider = tinyagent.harness_text_provenance(MODEL)
    provider.update(
        tool_budget=args.tool_budget,
        activity_token_budget=args.activity_token_budget,
        activity_output_limit=args.activity_output_limit,
        calendar_execution=CalendarBatch.protocol,
    )
    old_c = copy.copy(c)
    del old_c.evidence_brief, old_c.evidence_checks
    old_c.trial = parent
    parent_key = plan_key(
        old_c, old_week, [p for p in placements if p.editor.ordinal < 7], provider
    )
    require(
        all(meta[k] == v for k, v in provider.items())
        and c.agenda.digest(old_week) == meta["calendar_digest"]
        and c.agenda.entity_digest(old_week) == meta["entity_plan_digest"]
        and fingerprint(c.trial) == earlier["original_project_trial_digest"]
        and parent["mapping"] == c.trial["mapping"]
        and parent["window"]["full_calendar"] == c.agenda.digest(slots)
        and read(HISTORY / scene / "checkpoints/identity.json")["plan"] == parent_key,
        "Calendar, group or model drift",
    )
    prefix = [s for s in slots if s.ordinal == 0]
    require(
        len(prefix) == earlier["activities_by_day"][0]
        and len({s.user for s in prefix}) == 100,
        "Incomplete first day",
    )
    day_slots = {s.key for s in prefix}
    chosen, c.trial = window(c.trial, placements, day_slots)
    c.trial["window"]["full_calendar"] = parent["window"]["full_calendar"]
    # Archived keys are JSON arrays, whereas live Slot.key values are tuples.
    # Compare the complete ordered entries in the same representation.
    require(
        [r for r in parent["entries"] if tuple(r["editor"]) in day_slots]
        == json.loads(json.dumps(c.trial["entries"])),
        "Changed grouping",
    )
    cache = {}
    with (old / "private/decisions.jsonl").open() as f:
        require(
            json.loads(next(f)) == {"plan": parent_key}, "Mismatched prior decisions"
        )
        for i in range(len(prefix)):
            row = json.loads(next(f))
            trace = f"D0T{i}"
            require(
                row["trace"] == trace
                and row["digest"] == fingerprint([trace, row["calls"]])
                and row
                == read(HISTORY / scene / "checkpoints/day_00" / (trace + ".json")),
                "Invalid prior activity",
            )
            cache[trace] = row
    bound = dict(
        scene=scene,
        model=MODEL,
        parent=meta["run_id"],
        protocol=brief.VERSION,
        calendar=c.agenda.digest(prefix),
        entities=c.agenda.entity_digest(prefix),
        prior_decisions=fingerprint(cache),
        plan=plan_key(c, prefix, chosen, provider),
        activities=len(prefix),
        employee_days=100,
        checks=dict(
            Counter(
                c.evidence_checks[s.key][1]
                for s in prefix
                if s.key in c.evidence_checks
            )
        ),
        trial=fingerprint(c.trial),
    )
    return args, c, prefix, chosen, old, cache, bound


class MatchedBatch(billing.RelayCalendarBatch):
    """An archived decision is a candidate only. Revalidate every model input."""

    def propose(self, company, space, slot, trace, jobs, args, path):
        self.stop()
        prior = self.cache[trace]
        try:
            _, checked = activity(
                *snapshot(company, space), slot, trace, jobs, args, 0, prior
            )
        except ValueError as exc:
            if not input_changed(exc):
                raise
            return super().propose(company, space, slot, trace, jobs, args, path)
        require(checked == prior, "Changed parent transcript")
        publish(path, prior)
        return prior


def simulate(prepared, batch, send, path=None):
    args, c, slots, chosen, *_ = prepared

    def frozen(a, h):
        require(a is args and h, "Unexpected run")
        return c, slots, chosen

    with patch.object(run, "prepare", frozen), patch.object(tinyagent, "urlopen", send):
        if path is None:
            return run.simulate(args, horizon=True, batch=batch)
        with patch.object(
            run, "uuid4", return_value=UUID(read(path / "manifest.json")["run_id"])
        ):
            return run.simulate(args, horizon=True, batch=batch)


def live(prepared, root):
    args, _, _, _, _, cache, bound = prepared
    scene = bound["scene"]
    require(tinyagent.harness_text_backend() == "tinyagent", "Missing live backend")
    if (root / "state.json").exists():
        require(
            read(root / "state.json")["status"] != "completed",
            "Already completed. Use replay.",
        )
    billing.init(root, (scene,))
    if not (root / "budget.json").exists():
        publish(root / "budget.json", {"usd": 0.25})
    backend, rates, _ = billing.profile(MODEL)
    with patch.object(billing, "profile", return_value=(backend, rates, ORG)):
        send = billing.metered(root, scene, tinyagent.urlopen, MODEL)
    batch = MatchedBatch(root / "checkpoints", 6, stop=lambda: billing.stopping(root))
    batch.cache = cache
    path, meta = simulate(prepared, batch, send)
    require(
        meta["status"] == "completed"
        and meta["person_days"] == 100
        and meta["committed"] == bound["activities"]
        and meta["calendar_digest"] == bound["calendar"]
        and meta["entity_plan_digest"] == bound["entities"]
        and read(root / "checkpoints/identity.json")["plan"] == bound["plan"],
        "Incomplete simulation",
    )
    publish(
        root / "state.json",
        dict(
            status="completed", run=str(path), days=100, activities=meta["activities"]
        ),
    )
    print("completed", scene, meta["activities"], flush=True)


def verify(prepared, root):
    args, company, slots, _, _, cache, bound = prepared
    state = read(root / "state.json")
    path = root / "generation" / Path(state["run"]).name
    meta = read(path / "manifest.json")
    verify_brief(company, slots, meta)
    require(
        meta["status"] == state["status"] == "completed"
        and state["activities"] == meta["activities"] == len(cache)
        and state["days"] == meta["person_days"] == bound["employee_days"]
        and path.name == "enterprise-v1-" + meta["run_id"]
        and meta["run_id"] != bound["parent"]
        and meta["evidence_brief"] == brief.VERSION
        and meta["calendar_digest"] == bound["calendar"]
        and meta["entity_plan_digest"] == bound["entities"]
        and read(root / "checkpoints/identity.json")["plan"] == bound["plan"],
        "Wrong run identity",
    )
    hashes = {"manifest.json": digest(path / "manifest.json")}
    with TemporaryDirectory() as temp:
        args.output_dir = Path(temp) / "generation"
        # Replay in a detached journal, preserving the original progress file.
        from shutil import copytree

        journal = copytree(root / "checkpoints", Path(temp) / "journal")
        batch = CalendarBatch(journal, 6, replay_only=True)
        replay, info = simulate(prepared, batch, offline, path)
        require(info["reused_activities"] == len(cache), "Incomplete offline replay")
        require(
            {k: v for k, v in meta.items() if k != "reused_activities"}
            == {k: v for k, v in info.items() if k != "reused_activities"},
            "Run metadata differs at replay",
        )
        for part in ("public", "private"):
            exports = {p.name for p in (path / part).iterdir()}
            require(
                exports == {p.name for p in (replay / part).iterdir()},
                "Export set changed",
            )
            for name in sorted(exports):
                dst = Path(part) / name
                require(
                    digest(path / dst) == digest(replay / dst),
                    "Replay drift: " + str(dst),
                )
                hashes[str(dst)] = digest(path / dst)
    with closing(billing.connect(root)) as db:
        db.row_factory = sqlite3.Row
        usage = dict(db.execute("SELECT * FROM totals").fetchone())
        turns = Counter(
            r[0]
            for r in db.execute(
                "SELECT request_hash FROM calls WHERE error IS NULL AND http=200"
            )
        )
    require(
        not usage["inflight"] and turns.total() == usage["responses"], "Missing meter"
    )
    identical = 0
    for trace, prior in cache.items():
        row = read(root / "checkpoints/day_00" / (trace + ".json"))
        if row == prior:
            identical += 1
        else:
            turns.subtract(x["key"] for x in row["calls"])
    require(all(n >= 0 for n in turns.values()), "Missing measured requests")
    summary, receipts = audit(path)
    record = dict(
        run=path.name,
        baseline=bound["parent"],
        unchanged=identical,
        fresh=len(cache) - identical,
        usage=usage,
        extra_metered=turns.total(),
        hashes=hashes,
        audit=summary,
        receipts=receipts,
    )
    publish(root / "verification.json", record)
    print(
        bound["scene"],
        "replay OK",
        identical,
        len(cache) - identical,
        usage["estimate"],
        flush=True,
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("scene", choices=ORG)
    p.add_argument("--mode", choices=("plan", "live", "verify"), default="verify")
    opts = p.parse_args()
    os.umask(0o077)
    root = OUT / opts.scene
    prepared = prepare(opts.scene)
    bound = prepared[-1]
    if opts.mode == "plan":
        root.mkdir(parents=True, exist_ok=True)
        if not (root / "plan.json").exists():
            publish(root / "plan.json", bound)
    require(read(root / "plan.json") == bound, "Changed pilot plan")
    print(bound, flush=True)
    if opts.mode == "live":
        live(prepared, root)
    elif opts.mode == "verify":
        verify(prepared, root)


if __name__ == "__main__":
    main()
