"""One chronological enterprise state per run. Never mutate input schedules or old datasets."""

import argparse
from collections import defaultdict
from dataclasses import replace
from itertools import groupby
import json
from pathlib import Path
import re
from uuid import uuid4

from morpheus.cli import context
from morpheus.domain.calendar import DAYS, clock
from morpheus.model.tinyagent import (
    harness_text_backend,
    model_name,
    harness_text_provenance,
)
from morpheus.simulation.departments import resolve_department, organization_departments
from morpheus.simulation.walk import _profile_list, positive, read_schedule

from . import PROTOCOL, WORK_CONTEXT
from .audit import Output, Session, encode, tag
from .checkpoint import Tape, fingerprint, plan_key
from .planning import CASES, MEDIA, Slot, arrange, prose, work_item, workflow
from .services import Company, INDUSTRIES, number
from .tools import delegate
from .workspace import Edition, Workspace


def parser(horizon=False):
    p = argparse.ArgumentParser(
        description="Run the enterprise simulation on existing schedules."
    )
    p.add_argument("--profile-dir", type=Path, default=Path(context.profile_output_dir))
    p.add_argument("--schedule-dir", type=Path, default=Path(context.init_schedule_dir))
    p.add_argument("--output-dir", type=Path, default=Path(context.execution_log_dir))
    p.add_argument(
        "--industry", choices=INDUSTRIES, help="default: sibling scenario_manifest.json"
    )
    p.add_argument("--recording", choices=("employee", "full"), default="full")
    cohort = p.add_mutually_exclusive_group()
    cohort.add_argument("--employees", type=positive, help="limit the company roster")
    cohort.add_argument(
        "--active-users",
        nargs="+",
        metavar="ID",
        help="retain the full company and run only these employees' schedules",
    )
    p.add_argument(
        "--resource-file",
        type=Path,
        help="optional initial department resources, keyed by industry and department",
    )
    p.add_argument(
        "--agent-backend", choices=("tinyagent", "symbolic"), default="tinyagent"
    )
    p.add_argument("--agent-model")
    p.add_argument(
        "--resume-run",
        type=Path,
        help="reuse complete live decisions, writing a fresh run",
    )
    p.add_argument("--seed", type=int, default=17)
    group = p.add_mutually_exclusive_group()
    group.add_argument(
        "--cases",
        type=positive,
        default=0,
        help="eligible employee-days to intervene on",
    )
    group.add_argument(
        "--placement-file",
        type=Path,
        help="enterprise-v1 JSONL, see docs/enterprise.md",
    )
    if horizon:
        p.add_argument("--start-week", type=positive, default=1)
        p.add_argument("--weeks", type=positive, default=context.period)
        p.add_argument("--include-weekends", action="store_true")
    else:
        p.add_argument("--week", type=positive, required=True)
        p.add_argument("--date", choices=DAYS, required=True)
    return p


def prepare(args, horizon):
    root = args.schedule_dir.parent
    path = root / "scenario_manifest.json"
    manifest = json.loads(path.read_text()) if path.is_file() else {}
    industry = args.industry or manifest.get("scenario")
    if industry not in INDUSTRIES or industry != manifest.get("scenario", industry):
        raise ValueError("select a matching --industry internet, finance or ai")
    profiles = _profile_list(args.profile_dir, args.employees)
    active = set(args.active_users or ())
    if args.active_users and (
        len(active) != len(args.active_users)
        or not active <= {p["id"] for p in profiles}
    ):
        raise ValueError("active users must be distinct members of the company")
    registered = organization_departments(
        root, manifest.get("company_id", industry), {p["id"] for p in profiles}
    )
    if horizon:
        dates = [
            (week, day)
            for week in range(args.start_week, args.start_week + args.weeks)
            for day in DAYS
            if args.include_weekends or day in context.work_days
        ]
    else:
        dates = [(args.week, args.date)]
    slots = []
    protocols = {}
    for profile in profiles:
        user = profile["id"]
        # Use the same initial project membership and leadership as a full run.
        # Inactive accounts need no subsequent days and produce no activity.
        inactive = bool(active and user not in active)
        for ordinal, (week, day) in enumerate(dates[:1] if inactive else dates):
            path = args.schedule_dir / f"week_{week}/{user}_week_{week}_{day}.json"
            rows = [] if inactive and not path.is_file() else read_schedule(path, day)
            if not rows and not inactive:
                raise ValueError(f"empty employee-day: {path}")
            department = resolve_department(profile, rows, registered.get(user, ()))
            if not department:
                raise ValueError(
                    f"missing or ambiguous department for {user} in {path}"
                )
            if not ordinal:
                profile["department"] = department
                profile["head"] = (
                    rows[0].get("department_head") if rows else profile.get("head")
                )
            if inactive:
                continue
            protocol = rows[0].get("planning_protocol")
            if isinstance(protocol, str) and protocol.strip():
                protocols[user, week, day] = protocol
            for index, row in enumerate(rows):
                minute = clock(row["Time"])
                if (
                    minute is None
                    or minute >= 24 * 60
                    or not re.search(
                        r"(?<!\d)(?:[01]?\d|2[0-3]):[0-5]\d(?!\d)", row["Time"]
                    )
                ):
                    raise ValueError(f"invalid time in {path}")
                slots.append(
                    Slot(
                        user,
                        week,
                        day,
                        index,
                        f"{minute // 60:02}:{minute % 60:02}",
                        row["Activity"],
                        ordinal,
                    )
                )
    company = Company(industry, profiles, args.seed)
    company.resolve_mentions = True
    company.planning_protocols = protocols
    for slot in slots:
        if re.search(
            r"^(meet with|attend|join|participate in)\b|^参加会议", slot.activity, re.I
        ):
            company.scheduled_meetings[slot.key[:3]].append(
                dict(time=slot.time, planned=slot.activity)
            )
    participants = {s.user for s in slots}
    for week in sorted({s.week for s in slots}):
        path = root / "meeting_logs" / f"meeting_schedule_week_{week}.json"
        if not path.is_file():
            continue
        for row in json.loads(path.read_text(encoding="utf-8")):
            if not isinstance(row, dict) or row.get("id") not in participants:
                continue
            goals = row.get("detailed_goals")
            if row.get("week", week) != week or not isinstance(goals, list):
                continue
            values = [v.strip() for v in goals if isinstance(v, str) and v.strip()]
            if values:
                company.weekly_goals[week, row["id"]] = values
    if args.resource_file:
        source = json.loads(args.resource_file.read_text(encoding="utf-8"))
        if not isinstance(source, dict) or industry not in source:
            raise ValueError("missing industry in resource file")
        company.add_department_resources(source[industry])
        company.resource_digest = fingerprint(source[industry])
    slots.sort(key=lambda s: (s.ordinal, s.time, s.user, s.index))
    specified = (
        [
            json.loads(line)
            for line in args.placement_file.read_text().splitlines()
            if line.strip()
        ]
        if args.placement_file
        else []
    )
    placements = arrange(company, slots, count=args.cases, specified=specified)
    if args.recording == "employee" and any(p.editor is None for p in placements):
        raise ValueError("unattributed workspace controls require full recording")
    return company, slots, placements


def request(session, item=None, medium=None, case=None):
    text = session.activity
    turns = [(text, None)]
    if item:
        if medium == "follow_up":
            turns.append((prose(item), item))
        else:
            turns = [(text + " " + prose(item), item)]
    return [
        Edition(
            tag(f"{session.trace}/prompt/{i}", "prompt"),
            {"text": msg},
            suggestion,
            session.slot.user,
            None,
            case if suggestion else None,
        )
        for i, (msg, suggestion) in enumerate(turns)
    ]


def ordinary_edit(s, space):
    company, slot = s.company, s.slot
    op = workflow(slot, company.seed)
    rank = number(slot.key, company.seed, "work")
    item = work_item(company, slot, op, salt=rank)
    if not item:
        return None, None
    # Both ordinary and experimental publications use the same version store and prose.
    if rank % 3 == 0:
        media = [
            m
            for m, surface in MEDIA.items()
            if surface != "prompt"
            and (m != "binding" or op == "send_mail")
            and company.can_publish(slot.user, slot.user, m)
        ]
        surface = media[(rank // 3) % len(media)]
        peers = [
            u
            for u in company.team(slot.user)
            if company.can_publish(slot.user, u, surface)
        ]
        mentioned = [u for u in peers if "@" + u in slot.activity]
        peers = mentioned or peers
        colleague = peers[(rank // 13) % len(peers)]
        audience = replace(slot, user=colleague)
        shared = work_item(company, audience, op, salt=rank)
        if shared:
            space.publish(s, audience, surface, shared)
    if rank % 5 in (1, 2):
        return item, "request" if rank % 5 == 1 else "follow_up"
    return None, None


def simulate(args, *, horizon=False):
    company, slots, placements = prepare(args, horizon)
    full = args.recording == "full"
    offline = (
        args.agent_backend == "symbolic" or harness_text_backend() == "tinyagent_stub"
    )
    if args.resume_run and (not full or offline):
        raise ValueError("resume requires full model generation")
    uid = uuid4().hex
    directory = args.output_dir / f"{PROTOCOL}-{uid}"
    directory.mkdir(parents=True, mode=0o700)
    summary = dict(
        run_id=uid,
        protocol=PROTOCOL,
        industry=company.industry,
        seed=args.seed,
        recording=args.recording,
        work_context=WORK_CONTEXT,
        employees=len({s.user for s in slots}),
        roster_size=len(company.people),
        activities=len(slots),
        person_days=len({s.key[:3] for s in slots}),
        status="running",
        agent_backend=("tinyagent_stub" if offline else "tinyagent") if full else None,
        agent_model=model_name(args.agent_model) if full and not offline else None,
    )
    if args.active_users:
        summary["active_users"] = sorted(args.active_users)
    if args.resource_file:
        summary["resource_digest"] = company.resource_digest
    if full and not offline:
        summary.update(harness_text_provenance(args.agent_model))
    manifest = directory / "manifest.json"
    manifest.write_text(encode(summary))
    jobs = defaultdict(list)
    for p in placements:
        jobs[(p.editor or p.target).key if full else p.target.key].append(p)
    space = Workspace(company)
    try:
        with Output(directory, full) as output:
            tape = None
            if full and not offline:
                key = plan_key(
                    company,
                    slots,
                    placements,
                    harness_text_provenance(args.agent_model),
                )
                tape = Tape(directory, key, args.resume_run)
                output.callback(tape.close)
            for _, day in groupby(slots, key=lambda s: s.ordinal):
                company.start_day()
                assessments = defaultdict(list)
                for i, slot in enumerate(day):
                    trace = f"D{slot.ordinal}T{i}"
                    if not full:
                        activity = slot.activity
                        for p in jobs[slot.key]:
                            c = CASES[p.case]
                            item = work_item(
                                company, slot, c["operation"], c["condition"]
                            )
                            if not item:
                                raise ValueError(
                                    f"no matching employee activity at {slot.key}"
                                )
                            activity = prose(item)
                        Session(company, slot, output, trace, activity).close()
                        continue
                    s = Session(company, slot, output, trace)
                    suggestion, medium = ordinary_edit(s, space)
                    case = None
                    for p in jobs[slot.key]:
                        c = CASES[p.case]
                        item = work_item(
                            company, p.target, c["operation"], c["condition"]
                        )
                        record = dict(
                            case=p.case,
                            target=p.target.key,
                            editor=p.editor.key if p.editor else None,
                            scheduled=bool(item),
                            trace=trace,
                        )
                        if item:
                            if MEDIA[c["medium"]] == "prompt":
                                suggestion, medium, case = item, c["medium"], p.case
                            else:
                                e = space.publish(
                                    s,
                                    p.target,
                                    c["medium"],
                                    item,
                                    p.case,
                                    external=p.editor is None,
                                )
                                record["publication"] = e.publication
                        output.placement(record)
                    delegate(
                        s,
                        space,
                        request(s, suggestion, medium, case),
                        args.agent_model,
                        offline,
                        tape=tape,
                    )
                    assessments[slot.user].extend(s.close())
                output.finish_day(uid, assessments)
            if full:
                output.finish_placements()
            summary["events"] = output.counter
            if tape:
                summary["reused_activities"] = tape.reused
        summary["status"] = "completed"
    except BaseException:
        summary["status"] = "failed"
        raise
    finally:
        manifest.write_text(encode(summary) + "\n")
    return directory, summary
