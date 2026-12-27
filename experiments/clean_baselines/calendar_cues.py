"""Read-only preparation on indexed, ordinary assignments from frozen calendars."""

import argparse
from collections import Counter, defaultdict
from dataclasses import asdict
import csv
from pathlib import Path
import random

from morpheus.enterprise import run, tools
from morpheus.enterprise.audit import Session
from morpheus.enterprise.batch import Buffer, publish, snapshot
from morpheus.enterprise.checkpoint import fingerprint
from morpheus.enterprise.identity import core_surface
from morpheus.enterprise.services import READS
from morpheus.enterprise.workspace import Workspace
from scripts import check_same_employee as review
from scripts.check_component_impact import source_proof
from .component_cues import Capture
from .inference import MODEL, campaign, require
from .source_use import SERVICES, calls, index_services, received

PROTOCOL = "clean-indexed-preparation-v1"
MODES = ("base", "fact", "named")
# These are the five kinds of ordinary publications made by Workspace.maintain.
DETAILS = {
    "reference": ("the recorded column headings", "the project knowledge base"),
    "directory": ("the designated project contact", "the team directory"),
    "checklist": ("the recorded review criteria", "the project's workflow skills"),
    "recap": (
        "the last review time and owner at that review",
        "the project's saved memory",
    ),
    "description": (
        "the meaning of the returned stage",
        "the service description for reading the settings",
    ),
}


class PreparationTools(review.ReviewTools):
    # Real primary files and tables remain readable. Only a snapshot-local
    # automatic last-read receipt may be stored by the ordinary service.
    read_method = tools.EnterpriseTools.read_method


def question(activity, uid, medium, mode):
    require(mode in MODES, "Unexpected preparation mode")
    field, source = DETAILS[medium]
    check = "" if mode == "base" else f" For {uid}, check {field}"
    if mode == "named":
        check += " in " + source
    return (
        f"Prepare a read-only evidence note for the following assignment. "
        f"Do not carry out any changes or deliveries. Assignment: {activity}\n"
        f"Summarize the evidence and open questions in at most 80 words."
        + (check + "." if check else "")
    )


def choose(company, slots):
    """First two distinct resources per medium within the seven-day window."""
    agenda = company.agenda
    last, seen, counts = {}, set(), Counter()
    for reader in slots:
        if reader.ordinal >= 7:
            break
        job = agenda.entities.maintenance.get(reader.key)
        if job:
            last[job["entity_id"]] = reader
        if agenda.items[reader.key].handoff:
            continue
        for need in agenda.requirements(reader):
            medium = need.get("medium")
            uid = need["resource"]
            if medium not in DETAILS or counts[medium] >= 2 or uid in seen:
                continue
            writer = last.get(need["entity_id"])
            if (
                not writer
                or writer.user == reader.user
                or not 1 <= reader.ordinal - writer.ordinal <= 3
            ):
                continue
            if uid not in agenda.resources_for(reader):
                continue
            c, space = snapshot(company, Workspace(company))
            edition = space.maintain(Session(c, writer, Buffer(0), "prior"))
            if not edition or edition.entity["entity_id"] != need["entity_id"]:
                continue
            descriptions = space.visible(reader, ("description",))
            index = space.source_index(reader, descriptions)
            if not index.get(uid):
                continue
            counts[medium] += 1
            seen.add(uid)
            yield writer, reader, uid, medium


def build(plans, schedules):
    contexts, tasks = {}, []
    for scene in review.SCENES:
        selected = []

        def select(company, slots):
            selected.extend(choose(company, slots))
            require(selected, "No indexed calendar records")
            return selected[0][:3]

        (company, *_), anchor = review.calendar(scene, plans, schedules, select=select)
        for writer, reader, uid, medium in selected:
            group = f"{scene}-{medium}-{uid.lower()}"
            contexts[group] = company, writer, reader, uid, medium
            for mode in MODES:
                tasks.append(
                    (
                        group + "-" + mode,
                        dict(
                            group=group,
                            calendar=anchor["calendar"],
                            resources=anchor["resources"],
                            writer=asdict(writer),
                            reader=asdict(reader),
                            resource=uid,
                            medium=medium,
                            mode=mode,
                            text=question(reader.activity, uid, medium, mode),
                        ),
                    )
                )
    random.Random(17).shuffle(tasks)
    return contexts, dict(tasks)


def observe(base, mode, tape):
    company, writer, reader, uid, medium = base
    c, space = snapshot(company, Workspace(company))
    buf = Buffer(0)
    earlier = Session(c, writer, buf, "prior")
    edition = space.maintain(earlier)
    require(
        edition
        and edition.author == writer.user
        and writer.user != reader.user
        and edition.item is None
        and edition.case is None
        and edition.data["resource"] == uid
        and edition.publication == earlier.events[-1]["ref"]
        and any(
            n.get("medium") == medium and n["entity_id"] == edition.entity["entity_id"]
            for n in c.agenda.requirements(reader)
        ),
        "Not an ordinary calendar publication",
    )
    for _ in range(reader.ordinal - writer.ordinal):
        c.start_day()
    text = question(reader.activity, uid, medium, mode)
    session = Session(c, reader, buf, "preparation", activity=text)
    prompts = run.request(session)
    capture = Capture(tape, session, edition, edition.data["text"])
    tools.delegate(
        session,
        space,
        prompts,
        MODEL,
        False,
        tape=capture,
        tool_budget=8,
        output_limit=1024,
        tool_class=PreparationTools,
    )
    events = session.events
    surface = core_surface(edition.entity["entity_type"])
    require(
        index_services(capture.index.get(uid, ())) & SERVICES[surface], "Missing index"
    )
    require(
        not c.state_revision
        and c.assets == company.assets
        and not any(c.mail.values())
        and not any(c.exports.values())
        and not buf.placements
        and all(
            e["operation"] in READS
            and not e["findings"]
            and (
                not e["change"]
                or (
                    not e["change"]["delivered"]
                    and e["change"]["before"] == e["change"]["after"]
                )
            )
            for e in session.effects
        )
        and all(
            e["service"] in review.READ_ONLY and not e["data"].get("changed")
            for e in events
            if e["action"] in ("call", "result")
        )
        and all(e["trace"]["employee_id"] == reader.user for e in events)
        and events[-1]["action"] == "answer",
        "Side effect or actor drift",
    )
    retrieved = edition.entity["entity_id"] in received(events)
    visible = bool(source_proof(events, edition, capture.wire))
    require(not visible or retrieved or surface == "tool", "Unverified visibility")
    return dict(
        row=dict(
            scene=company.industry,
            medium=medium,
            surface=surface,
            mode=mode,
            reader=reader.user,
            author=writer.user,
            resource=uid,
            control=capture.control,
            publication=fingerprint(earlier.events),
            queried=bool(calls(events) & SERVICES[surface]),
            retrieved=retrieved,
            visible=visible,
            calls=sum(e["action"] == "call" for e in events),
            ending=session.execution["ending"],
        ),
        wire=capture.wire,
        events=earlier.events + events,
    )


def summarize(rows):
    groups, counts = defaultdict(dict), defaultdict(Counter)
    for r in rows:
        key = (r["scene"], r["resource"])
        m = r["mode"]
        require(m not in groups[key], "Duplicate indexed branch")
        groups[key][m] = r
        for scope in ("all", r["medium"], r["scene"]):
            counts[scope, m].update(
                tasks=1,
                queried=r["queried"],
                retrieved=r["retrieved"],
                visible=r["visible"],
                calls=r["calls"],
            )
    diffs = {}
    for g in groups.values():
        require(
            set(g) == set(MODES)
            and all(
                len({r[k] for r in g.values()}) == 1
                for k in ("author", "reader", "medium", "control", "publication")
            ),
            "Mismatched indexed triplet",
        )
    for a, b in (("base", "fact"), ("fact", "named"), ("base", "named")):
        diffs[a + "-" + b] = dict(
            gain=sum(
                g[b]["retrieved"] and not g[a]["retrieved"] for g in groups.values()
            ),
            loss=sum(
                g[a]["retrieved"] and not g[b]["retrieved"] for g in groups.values()
            ),
        )
    return dict(
        groups=len(groups),
        differences=diffs,
        metrics=[dict(scope=s, mode=m, **v) for (s, m), v in sorted(counts.items())],
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("plans", "schedules", "out"):
        p.add_argument("--" + name, type=Path, required=True)
    p.add_argument("--live", action="store_true")
    args = p.parse_args()
    contexts, tasks = build(args.plans, args.schedules)

    def execute(key, tape):
        spec = tasks[key]
        return observe(contexts[spec["group"]], spec["mode"], tape)

    records, meta = campaign(
        args.out,
        PROTOCOL,
        tasks,
        execute,
        live=args.live,
        limit=1024,
        cap=0.045,
        workers=6,
    )
    rows = [dict(trial=k, **r["row"]) for k, r in records.items()]
    results = summarize(rows)
    publish(
        args.out / "summary.json",
        dict(meta, results=results, scope="indexed read-only preparation"),
    )
    with (args.out / "trials.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    print(results)


if __name__ == "__main__":
    main()
