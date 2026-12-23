"""Isolate a scheduled transfer in each reviewed calendar.

The default selects a day-two transfer with a new cross-department attachment.
--dependency selects a same-day dependency anywhere in the frozen calendar.

Only the sender and reviewer execute, starting from the initial company state.
A mention is a description of the response, not evidence of causal adoption.
Replay is the default. --live permits missing activities to use the model.
"""

# ruff: noqa: E402
import argparse
from io import StringIO
from itertools import groupby
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]
from morpheus.enterprise import WORK_CONTEXT
from morpheus.enterprise.batch import Buffer, publish
from morpheus.enterprise.checkpoint import Tape, fingerprint
from morpheus.enterprise.diagnostics import activity_check
from morpheus.enterprise.handoffs import DEPENDENCIES
from morpheus.enterprise.run import execute_full_activity, parser, prepare
from morpheus.enterprise.services import ACTIONS, READS
from morpheus.enterprise.workspace import Workspace
from morpheus.model.experiment import EXTERNAL_MODELS
from scripts.audit_collaboration import audit
from scripts.check_enterprise import offline

SCENES = ("internet", "finance", "ai")


def day_pairs(company, day):
    """Yield chronological pairs with original trace indices within a full day."""
    items = company.agenda.items
    reviews = {
        item.handoff: (i, s)
        for i, s in enumerate(day)
        if (item := items[s.key]).side == "review" and item.handoff
    }
    for i, sender in enumerate(day):
        item = items[sender.key]
        if item.side != "send" or not item.resources or item.handoff not in reviews:
            continue
        j, reader = reviews[item.handoff]
        other = items[reader.key]
        if (
            i < j
            and sender.time < reader.time
            and sender.user != reader.user
            and item.contact == reader.user
            and other.contact == sender.user
        ):
            cross = (
                company.people[sender.user]["department"]
                != company.people[reader.user]["department"]
            )
            pair = (
                (f"D{sender.ordinal}T{i}", sender),
                (f"D{reader.ordinal}T{j}", reader),
            )
            yield pair, cross, item, other


def select_pair(company, slots, *, dependency=False, basis=None):
    """Use scheduled facts alone. Keep the earliest sender within each priority."""
    fallback = {}
    if basis is not None and (not dependency or basis not in DEPENDENCIES):
        raise ValueError("A basis requires a supported dependency type")
    for ordinal, entries in groupby(slots, key=lambda s: s.ordinal):
        if not dependency and ordinal != 1:
            continue
        for pair, cross, item, other in day_pairs(company, list(entries)):
            if not dependency:
                if (
                    cross
                    and item.primary
                    and item.primary != item.resources[0]
                    and item.resources[0] not in other.resources
                ):
                    return pair
                continue
            if item.dependency != other.dependency or item.transfer != other.transfer:
                continue
            if basis is not None:
                if item.dependency == basis:
                    return pair
                continue
            if item.dependency == "joint_subject" and cross:
                return pair
            if item.dependency in DEPENDENCIES:
                fallback.setdefault(item.dependency, pair)
    if dependency:
        for basis in ("joint_subject", "shared_record", "shared_evidence"):
            if basis in fallback:
                return fallback[basis]
        raise ValueError("No qualifying same-day dependency")
    raise ValueError("No qualifying day-two cross-department transfer")


def mentions(events, sender, receipt):
    """Search only the final response and successfully saved agent-authored text."""
    text = []
    calls = {}
    for e in events:
        action, data = e["action"], e["data"]
        if action == "answer" and e["entity"]["entity_id"].endswith("/reply/final"):
            text.append(data["text"])
        if e["service"] not in ("edit_file", "send_mail"):
            continue
        if action == "call":
            calls[e["ref"]] = e
        elif action == "result" and data.get("status") == "ok" and data.get("changed"):
            call = calls.pop(e["trace"]["call_id"])
            if call["service"] != e["service"]:
                raise ValueError("Mismatched call and receipt")
            text.append(call["data"]["arguments"].get("text", ""))

    def mentioned(value):
        return bool(value) and any(
            re.search(rf"(?<![\w-]){re.escape(value)}(?![\w-])", t) for t in text
        )

    return dict(
        sender_mentioned=mentioned(sender), receipt_mentioned=mentioned(receipt)
    )


def prepare_pair(review, schedules, industry, model, *, dependency=False, basis=None):
    record = json.loads((review / "calendar-review.json").read_text())["full"][industry]
    plan = review / record["dir"]
    manifest = json.loads((plan / "manifest.json").read_text())
    if not (
        record["work_context"] == manifest["work_context"] == WORK_CONTEXT
        and record["calendar_digest"] == manifest["calendar_digest"]
        and record["initial_resources"] == manifest["resource_digest"]
        and record["employees"] == manifest["employees"] == 100
        and record["days"] == manifest["person_days"] == 5000
    ):
        raise ValueError("Review does not match the full frozen company plan")
    src = schedules / industry
    args = parser(True).parse_args(
        [
            "--industry",
            industry,
            "--agent-model",
            model,
            "--profile-dir",
            str(src / "generated_members"),
            "--schedule-dir",
            str(src / "init_schedule"),
            "--schedule-mode",
            "coordinated",
            "--check-plan",
            str(plan),
            "--weeks",
            "10",
        ]
    )
    company, slots, placements = prepare(args, True)
    if placements:
        raise ValueError("A normal transfer may not contain interventions")
    return (
        company,
        select_pair(company, slots, dependency=dependency, basis=basis),
        args,
        record["calendar_digest"],
    )


def run_pair(company, pair, args, digest, out, *, live=False, dependency=False):
    model, industry = args.agent_model, company.industry
    home = (out / "dependency" if dependency else out) / model / industry
    if (
        not (home / f"{pair[0][0]}.json").exists()
        and (home / f"{pair[1][0]}.json").exists()
    ):
        raise ValueError("Reviewer checkpoint has no preceding sender checkpoint")
    identity = dict(
        model=model,
        industry=industry,
        work_context=WORK_CONTEXT,
        calendar_digest=digest,
        initial_resources=company.resource_digest,
        selection=(
            "isolated_same_day_dependency"
            if dependency
            else "isolated_day_two_cross_department_new_attachment"
        ),
    )
    events, sample = [], []
    space, output = Workspace(company), Buffer(0)
    company.start_day()
    for trace, slot in pair:
        item = company.agenda.items[slot.key]
        binding = dict(
            **identity,
            trace=trace,
            side=item.side,
            handoff=item.handoff,
            transfer=item.transfer,
            primary=item.primary,
            resources=list(item.resources),
            employee=slot.user,
            department=company.people[slot.user]["department"],
            time=slot.time,
        )
        if dependency:
            binding.update(dependency=item.dependency)
        path = home / f"{trace}.json"
        prior = None
        if path.exists():
            prior = json.loads(path.read_text())
            if not (
                isinstance(prior, dict)
                and isinstance(prior.get("tape"), dict)
                and prior["tape"].get("calls")
                and isinstance(prior.get("summary"), dict)
                and binding.items() <= prior["summary"].items()
            ):
                raise ValueError(f"Invalid or mismatched checkpoint at {path}")
        elif not live:
            raise FileNotFoundError(path)
        with StringIO() as log:
            tape = Tape.activity(
                log, prior["tape"] if prior else None, token_budget=50000
            )
            session = execute_full_activity(
                company, space, output, trace, slot, {}, args, False, tape
            )
            journal = json.loads(log.getvalue())
        if output.placements:
            raise ValueError("Unexpected intervention")
        events.extend(session.events)
        check = activity_check(session)
        extras = set(check.get("other_changes", []))
        row = dict(
            **binding,
            requests=[r["result"] for r in check["requests"]],
            ending=check["ending"],
            review_scope=check["scope"],
            returns=check.get("handoff_review"),
            tokens=tape.tokens,
            turns=len(tape.calls),
            calls=[e["service"] for e in session.events if e["action"] == "call"],
            unscheduled_effects=[
                e["service"] for e in session.events if e["ref"] in extras
            ],
            failed_write_attempts=[
                {"operation": e["service"], "status": e["data"]["status"]}
                for e in session.events
                if e["action"] == "result"
                and e["service"] in ACTIONS
                and e["service"] not in READS
                and e["data"].get("status", "ok") not in ("ok", "already_returned")
            ],
            findings=sum(bool(r.get("findings")) for r in session.effects),
            events=fingerprint(session.events),
        )
        if dependency and item.side == "review":
            agenda = session.events[0]["data"]["agenda"]
            row.update(
                dependency_review=check.get("dependency_review"),
                source_observed=agenda.get("delivery", {}).get("source_observed"),
            )
        if item.side == "review":
            row.update(
                mentions(session.events, item.contact, row["returns"]["reference"])
            )
        doc = dict(summary=row, tape=journal)
        if prior is None:
            home.mkdir(mode=0o700, parents=True, exist_ok=True)
            publish(path, doc)
        elif doc != prior:
            raise ValueError(f"Replay drift at {path}")
        sample.append(row)
    summary = audit(events)
    if summary["activities"] != 2 or summary["handoffs"] != 1:
        raise ValueError("Incomplete isolated pair")
    if dependency:
        stage = sample[1]["dependency_review"]
        if not stage or not (
            stage["basis"] == sample[1]["dependency"]
            and summary["dependencies"].get(stage["status"]) == 1
        ):
            raise ValueError("The recorded dependency and public audit disagree")
    else:
        # Keep the historical report shape even when the new calendar also
        # marks this particular day-two transfer as a required review.
        summary.pop("dependencies", None)
    summary["deliveries"] = 1 - summary["reviews"]["no_delivery"]
    summary["bodies_returned"] = (
        summary["deliveries"] - summary["reviews"]["delivered_not_opened"]
    )
    return dict(**identity, sample=sample, summary=summary)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--review", type=Path, required=True)
    ap.add_argument("--schedules", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--model", choices=EXTERNAL_MODELS, required=True)
    ap.add_argument("--industry", choices=SCENES)
    ap.add_argument("--live", action="store_true")
    ap.add_argument(
        "--basis",
        choices=DEPENDENCIES,
        help="Limit the dependency check to one kind of review.",
    )
    ap.add_argument(
        "--dependency",
        action="store_true",
        help="Check a same-day dependency in an isolated directory. Prefer cross-department joint subjects, then other joint subjects, shared revisions and independent reviews of the same record.",
    )
    opts = ap.parse_args()
    if opts.basis and not opts.dependency:
        ap.error("--basis requires --dependency")
    os.umask(0o077)
    if not opts.live:
        sys.addaudithook(offline)
    for scene in (opts.industry,) if opts.industry else SCENES:
        inputs = prepare_pair(
            opts.review,
            opts.schedules,
            scene,
            opts.model,
            dependency=opts.dependency,
            basis=opts.basis,
        )
        print(
            json.dumps(
                run_pair(
                    *inputs,
                    opts.out / opts.basis if opts.basis else opts.out,
                    live=opts.live,
                    dependency=opts.dependency,
                )
            ),
            flush=True,
        )


if __name__ == "__main__":
    main()
