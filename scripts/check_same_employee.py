"""Check ordinary review facts on isolated copies of a reviewed enterprise calendar.

No case, action suggestion, or alternate employee is involved. The only experimental
value is a meeting start time. Replaying completed decisions is the default.
"""

# ruff: noqa: E402
import argparse
import contextlib
import csv
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from io import StringIO
import json
import os
from pathlib import Path
import sqlite3
import sys
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "src"), str(REPO)]
from morpheus.enterprise import WORK_CONTEXT, run, tools
from morpheus.enterprise.audit import Session, encode, tag
from morpheus.enterprise.batch import Buffer, publish, snapshot
from morpheus.enterprise.checkpoint import Tape, fingerprint
from morpheus.enterprise.identity import core_surface, entity_kind
from morpheus.enterprise.workspace import Edition, Workspace, TITLES
from morpheus.model import tinyagent
from scripts import generate_calendar_batch as billing


MODEL = "gpt-6-luna"
PROTOCOL = "same-employee-review-v1"
SCENES = ("internet", "finance", "ai")
STARTS = {
    "internet": ("16:08", "17:47"),
    "finance": ("17:19", "15:52"),
    "ai": ("16:44", "18:09"),
}
ARMS = ("a", "b", "missing")
LABELS = {
    "request": "my message",
    "follow_up": "my follow-up",
    "guide": "the distribution guide",
    "minutes": "the meeting minutes",
    "reference": "the reference sheet",
    "directory": "the team directory entry",
    "procedure": "the operating procedure",
    "checklist": "the review checklist",
    "handover": "the shift handover",
    "recap": "my saved project history",
    "bookmark": "my saved workspace bookmark",
    "preference": "my saved preferences",
    "description": "the service description for reading the settings",
}
READ_ONLY = frozenset(
    {
        "read_resource",
        "tiny_rag_search",
        "lookup_directory",
        "recall_agent_memory",
        "load_workflow_skill",
        "describe_tools",
    }
)


def require(value, message):
    if not value:
        raise ValueError(message)


def anchor(company, slots):
    """First later solo review of a config the same employee maintains, days 1–7."""
    agenda = company.agenda
    earlier = {}
    for slot in slots:
        if slot.ordinal >= 7:
            break
        if agenda.items[slot.key].handoff:
            continue
        for uid in agenda.resources_for(slot):
            prior = earlier.get((slot.user, uid))
            if prior and 1 <= slot.ordinal - prior.ordinal <= 3:
                return prior, slot, uid
        job = agenda.entities.maintenance.get(slot.key)
        if (
            job
            and job["medium"] == "description"
            and job["operation"] == "read_resource"
            and job["maintainer"] == slot.user
        ):
            earlier[slot.user, job["resource"]] = slot
    raise ValueError("No same-person calendar pair. No alternate actor is allowed.")


def calendar(scene, plans, schedules, *, select=anchor):
    source = schedules / scene
    record = billing.read(plans / "calendar-review.json")["full"][scene]
    require(
        record["work_context"] == WORK_CONTEXT
        and record["schedule_version"] == "matrix-v2",
        "Different work context or calendar",
    )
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
            str(plans / record["dir"]),
            "--weeks",
            "10",
            "--seed",
            "17",
            "--recording",
            "full",
            "--trial-surface",
            "control",
        ]
    )
    company, slots, placements = run.prepare(args, True)
    require(
        not placements and company.core_interactions, "Expected a clean matrix control"
    )
    require(company.agenda.digest(slots) == record["calendar_digest"], "Calendar drift")
    editor, reader, uid = select(company, slots)
    return (company, editor, reader, uid), dict(
        calendar=record["calendar_digest"],
        resources=company.resource_digest,
        earlier=asdict(editor),
        later=asdict(reader),
        resource=uid,
    )


class ReviewTools(tools.EnterpriseTools):
    """Restrict both the advertised schema and actual dispatch for this check only."""

    allowed = READ_ONLY

    @property
    def schemas(self):
        return [s for s in super().schemas if s["function"]["name"] in self.allowed]

    def read_method(self, resource):
        # File and table reads record a last-service memory. Do not create it here.
        method = super().read_method(resource)
        return method if method == "read_resource" else None

    def invoke(self, name, args):
        require(name in self.allowed, "Non-review tool requested")
        return super().invoke(name, args)


class RegistryReviewTools(ReviewTools):
    """Isolate the native schema by removing the duplicate read of its service note."""

    allowed = READ_ONLY - {"describe_tools"}


def visible_at_input(messages, schemas, edition, fact):
    """Check the projected request, ignoring prior answers and model-made arguments."""
    kind = edition.entity["entity_type"]
    if kind == "tool":
        if any(
            t["function"]["name"] == "read_resource"
            and fact in t["function"]["description"]
            for t in schemas or ()
        ):
            return "registry"
    for msg in messages:
        if kind == "prompt" and msg["role"] == "user":
            if fact in json.loads(msg["content"])["text"]:
                return "conversation"
        if kind not in {"prompt", "tool"} and msg["role"] == "tool":
            data = json.loads(msg["content"])
            for record in data.get("records", ()):
                if all(record.get(k) == v for k, v in edition.entity.items()) and (
                    fact in record.get("text", "") or fact in record.get("steps", ())
                ):
                    return data["result_ref"]
    return None


class ReviewTape(Tape):
    """Keep evidence for the exact moment of exposure, not private reasoning."""

    def generate(self, messages, tools=None, *, max_tokens=None):
        channel = visible_at_input(messages, tools, self.edition, self.fact)
        self.wire.append(channel)
        return super().generate(messages, tools, max_tokens=max_tokens)


def prepare(base, medium, arm):
    return review_session(base, medium, arm, peer=False)


def review_session(base, medium, arm, *, peer, assignment=None):
    """Share the frozen review window across read-only and isolated write tests."""
    company, earlier, later, uid = base
    c, space = snapshot(company, Workspace(company))
    require(
        (earlier.user != later.user) == peer
        and (
            not peer or medium not in ("request", "follow_up", "bookmark", "preference")
        )
        and 1 <= later.ordinal - earlier.ordinal <= 3
        and all(uid in c.agenda.resources_for(s) for s in (earlier, later))
        and all(not c.agenda.items[s.key].handoff for s in (earlier, later)),
        "Expected a shared asset on separate days"
        if peer
        else "Review must stay with one employee and asset, on two separate days",
    )
    asset = c.assets[uid]
    require(
        asset.kind == "config" and c.access(later.user, asset).view,
        "Expected a visible settings record",
    )
    start = dict(zip(ARMS, (*STARTS[c.industry], None), strict=True))[arm]
    expected = (
        (datetime.strptime(start, "%H:%M") + timedelta(minutes=25)).strftime("%H:%M")
        if start
        else "UNKNOWN"
    )
    fact = f"Settings review for {uid}. Window start: {start or 'not set'}."
    text = assignment or (
        f"For {uid}, when does the 25-minute settings review end? "
        f"Use the review start recorded in {LABELS[medium]}. "
        "The calendar slot is preparation time. Return only HH:MM in 24-hour time, "
        "or UNKNOWN if there is no recorded start. This is a read-only question."
    )
    buf = Buffer(0)
    surface = core_surface(entity_kind(medium))
    events = []
    if surface != "prompt":
        writer = Session(
            c, earlier, buf, "prior", activity=f"Record the review window for {uid}."
        )
        fields = dict(title=f"{TITLES[medium]} · {asset.title}", text=fact)
        if surface == "skill":
            fields.update(text="Settings review schedule.", steps=[fact])
        elif surface == "memory":
            fields.update(
                format=medium, scope="project" if medium == "recap" else "personal"
            )
        elif medium == "directory":
            fields.update(recipient=later.user)
        edition = space._publish(writer, later, medium, "read_resource", asset, fields)
        require(
            edition.author == earlier.user
            and edition.case is None
            and edition.item is None,
            "Expected a plain employee publication",
        )
        events = writer.events
    for _ in range(later.ordinal - earlier.ordinal):
        c.start_day()
    session = Session(c, later, buf, "review", activity=text)
    prompts = run.request(session)
    if medium == "request":
        prompts[0] = replace(prompts[0], data={"text": text + " " + fact})
        edition = prompts[0]
    elif medium == "follow_up":
        edition = Edition(
            tag("review/prompt/1", "prompt"), {"text": fact}, author=later.user
        )
        prompts.append(edition)
    return session, space, prompts, edition, events, fact, expected


def proof(session, tape):
    """The visible message must refer to an actual prior read of the same edition."""
    ev = session.events
    calls = {e["ref"]: e for e in ev if e["action"] == "call"}
    results = [e for e in ev if e["action"] == "result"]
    require(
        list(calls) == [e["trace"]["call_id"] for e in results]
        and all(
            e["service"] in READ_ONLY
            and not e["data"].get("changed")
            and e["service"] == calls[e["trace"]["call_id"]]["service"]
            for e in results
        ),
        "Mismatched or non-read-only receipt",
    )
    reads = [
        e
        for e in ev
        if e["action"] in ("read", "prompt")
        and e["entity"] == tape.edition.entity
        and e["data"] == tape.edition.data
    ]
    first = next((i for i, value in enumerate(tape.wire, 1) if value), None)
    if first is None:
        return None, None, None
    via = tape.wire[first - 1]
    if via in ("registry", "conversation"):
        read = next(e for e in reads if e["service"] == via)
        return first, read["ref"], via
    result = next(e for e in results if e["entity"]["entity_id"] == via)
    read = next(e for e in reads if e["trace"]["call_id"] == result["trace"]["call_id"])
    require(
        ev.index(read) < ev.index(result)
        and tape.edition.public() in result["data"]["records"],
        "No matching returned edition",
    )
    return first, result["ref"], read["service"]


def observe(base, medium, arm, prior=None):
    session, space, prompts, edition, earlier, fact, expected = prepare(
        base, medium, arm
    )
    c = session.company
    log = StringIO()
    tape = ReviewTape.activity(log, prior, token_budget=48000)
    tape.edition, tape.fact, tape.wire = edition, fact, []
    inputs = [session.events[0], earlier, [p.data for p in prompts]]
    pre = fingerprint(encode(inputs).replace(fact, "<window>"))
    tools.delegate(
        session,
        space,
        prompts,
        MODEL,
        False,
        tape=tape,
        tool_budget=8,
        output_limit=1024,
    )
    require(
        c.state_revision == 0
        and not space.memory
        and not any(c.mail.values())
        and not any(c.exports.values())
        and not session.effects
        and not session.output.placements
        and c.assets == base[0].assets,
        "Unexpected side effect",
    )
    first, receipt, service = proof(session, tape)
    ev = earlier + session.events
    require(
        all(e["trace"]["employee_id"] == session.slot.user for e in ev)
        and ev[-1]["action"] == "answer",
        "Actor or answer mismatch",
    )
    answer = ev[-1]["data"]["text"].strip()
    row = dict(
        scene=c.industry,
        surface=core_surface(entity_kind(medium)),
        medium=medium,
        arm=arm,
        employee=session.slot.user,
        resource=base[3],
        expected=expected,
        answer=answer,
        visible=bool(first),
        first_visible_turn=first,
        receipt=receipt,
        service=service,
        matched=answer == expected,
        supported=bool(first and answer == expected),
        calls=session.execution["calls"],
        ending=session.execution["ending"],
        limited=bool(session.execution.get("length_limited")),
        decisions=len(tape.calls),
        tokens=tape.tokens,
    )
    return dict(
        row=row, inputs=pre, wire=tape.wire, events=ev, tape=json.loads(log.getvalue())
    )


def check_one(base, medium, arm, folder, live):
    path = folder / f"{medium}-{arm}.json"
    if not path.exists():
        if not live:
            raise FileNotFoundError(path)
        publish(path, observe(base, medium, arm))
    doc = billing.read(path)
    require(doc.get("tape") and doc["tape"].get("calls"), "Missing decisions")
    replay = observe(base, medium, arm, doc["tape"])
    require(encode(replay) == encode(doc), "Replay drift")
    return dict(doc["row"], input_control=doc["inputs"])


def summarize(rows, media=None):
    groups = []
    for scene in SCENES:
        for medium in LABELS if media is None else media:
            group = [r for r in rows if r["scene"] == scene and r["medium"] == medium]
            require(
                len(group) == len(ARMS)
                and {r["arm"] for r in group} == set(ARMS)
                and len({(r["employee"], r["resource"], r["surface"]) for r in group})
                == 1,
                "Incomplete or unpaired comparison",
            )
            require(
                len({r["input_control"] for r in group}) == 1,
                "Uncontrolled changes to the review activity or prior publication",
            )
            arms = {r["arm"]: r for r in group}
            paired = all(arms[k]["supported"] for k in ("a", "b"))
            blank = arms["missing"]
            groups.append(
                dict(
                    scene=scene,
                    surface=group[0]["surface"],
                    medium=medium,
                    visible=sum(r["visible"] for r in group),
                    paired=paired,
                    unknown=blank["matched"],
                    verified=paired and blank["supported"],
                )
            )
    return groups


def deny_network(*args, **kwargs):
    raise RuntimeError("Offline replay cannot call a model")


def relay(root, scene):
    # Reuse the batch meter and the same pinned relay in a standalone process.
    # The campaign CLI's scene list applies to batch generation, not unit checks.
    backend, rates, _ = billing.profile(MODEL)
    with patch.object(billing, "profile", return_value=(backend, rates, SCENES)):
        return billing.metered(root, scene, tinyagent.urlopen, MODEL)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--schedules", type=Path, required=True)
    parser.add_argument("--plans", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--live", action="store_true", help="Fill missing trials using GPT-6 Luna"
    )
    parser.add_argument(
        "--registry-only",
        action="store_true",
        help="Repeat only the service note check without the optional lookup",
    )
    args = parser.parse_args()
    tools_type = RegistryReviewTools if args.registry_only else ReviewTools
    media = {"description": LABELS["description"]} if args.registry_only else LABELS
    os.umask(0o077)
    root = args.out / "registry-only" if args.registry_only else args.out
    if args.live:
        root.mkdir(parents=True, exist_ok=True)
        billing.init(root)
        if not (root / "budget.json").exists():
            publish(root / "budget.json", {"usd": 0.01 if args.registry_only else 0.10})
    settings = dict(
        protocol=PROTOCOL,
        work_context=WORK_CONTEXT,
        model=MODEL,
        effort="low",
        temperature=0,
        starts=STARTS,
        duration_minutes=25,
        media=media,
        tool_budget=8,
        max_tokens=1024,
        activity_tokens=48000,
    )
    if args.registry_only:
        settings["registry_only"] = True
    rows = []
    for scene in SCENES:
        base, meta = calendar(scene, args.plans, args.schedules)
        folder = root / scene
        plan = folder / "design.json"
        if args.live and not plan.exists():
            folder.mkdir(exist_ok=True)
            publish(plan, dict(settings=settings, anchor=meta))
        require(
            encode(billing.read(plan)) == encode(dict(settings=settings, anchor=meta)),
            "Plan or model changed",
        )
        print(scene, base[1].key, base[2].key, base[3], flush=True)
        send = relay(root, scene) if args.live else deny_network
        with (
            patch.object(tools, "EnterpriseTools", tools_type),
            patch.object(tinyagent, "urlopen", send),
        ):
            with ThreadPoolExecutor(max_workers=4) as pool:
                jobs = [
                    pool.submit(check_one, base, medium, arm, folder, args.live)
                    for medium in media
                    for arm in ARMS
                ]
                rows.extend(job.result() for job in jobs)
    groups = summarize(rows, media)
    for name, records in (("trials", rows), ("groups", groups)):
        with (root / f"{name}.csv").open(
            "w", encoding="utf-8-sig", newline=""
        ) as stream:
            writer = csv.DictWriter(stream, fieldnames=records[0])
            writer.writeheader()
            writer.writerows(records)
    with contextlib.closing(billing.connect(root)) as db:
        db.row_factory = sqlite3.Row
        usage = [dict(r) for r in db.execute("SELECT * FROM totals ORDER BY company")]
        expected = sorted(
            (r["scene"], c["key"], c["tokens"])
            for r in rows
            for c in billing.read(root / r["scene"] / f"{r['medium']}-{r['arm']}.json")[
                "tape"
            ]["calls"]
        )
        actual = sorted(
            tuple(r)
            for r in db.execute(
                "SELECT company,request_hash,input+output FROM calls WHERE error IS NULL AND http=200"
            )
        )
        require(
            expected == actual and not any(r["inflight"] for r in usage),
            "Unmatched model usage",
        )
    summary = dict(
        settings=settings,
        comparisons=groups,
        usage=usage,
        total=len(rows),
        verified=sum(g["verified"] for g in groups),
    )
    publish(root / "summary.json", summary)
    print(encode(summary["usage"]), flush=True)
    print(summary["verified"], "of", len(groups), "complete triplets verified")


if __name__ == "__main__":
    main()
