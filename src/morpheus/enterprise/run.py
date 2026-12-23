"""One chronological enterprise state per run. Never mutate input schedules or old datasets."""

import argparse
from collections import defaultdict
from dataclasses import asdict, replace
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
from morpheus.planning.departments import resolve_department, organization_departments
from morpheus.planning.inputs import read_profiles, positive, read_schedule
from morpheus.planning.agenda import Agenda, validate_draft
from morpheus.planning.hierarchy import build_hierarchy
from morpheus.planning.workplace import VERSION, employee_inputs, setup_materials

from . import DEFAULT_ACTIVITY_OUTPUT_LIMIT, DEFAULT_TOOL_BUDGET, PROTOCOL, WORK_CONTEXT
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
    p.add_argument(
        "--schedule-mode",
        choices=("auto", "coordinated", "original"),
        default="auto",
        help="coordinate enterprise calendars, or preserve an archived schedule verbatim",
    )
    p.add_argument(
        "--plan-only",
        action="store_true",
        help="export the initial business agenda without running agents",
    )
    p.add_argument(
        "--check-plan",
        type=Path,
        help="require the same initial calendar and resources as a plan-only directory",
    )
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
        "--tool-budget",
        type=positive,
        default=DEFAULT_TOOL_BUDGET,
        help="per-activity tool calls before a text-only final turn (default: %(default)s, finish the current batch)",
    )
    p.add_argument(
        "--activity-output-limit",
        type=positive,
        default=DEFAULT_ACTIVITY_OUTPUT_LIMIT,
        help="maximum output tokens per regular agent turn (default: %(default)s)",
    )
    p.add_argument(
        "--activity-token-budget",
        type=positive,
        help="optional per-activity token threshold for live generation, checked between batches",
    )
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
    mode = args.schedule_mode
    if mode == "auto":
        if args.resume_run:
            previous = json.loads((args.resume_run / "manifest.json").read_text())
            mode = previous.get("schedule_mode", "original")
        elif manifest.get("schedule_version") == VERSION or (
            manifest.get("scenario")
            and (root / "meeting_logs/hierarchy.json").is_file()
        ):
            mode = "coordinated"
        else:
            mode = "original"
    coordinated = mode == "coordinated"
    if args.check_plan and not coordinated:
        raise ValueError("Checking an agenda requires coordinated scheduling")
    if args.plan_only and (
        not coordinated or args.resume_run or args.cases or args.placement_file
    ):
        raise ValueError(
            "--plan-only needs a coordinated calendar without a resume or intervention"
        )
    industry = args.industry or manifest.get("scenario")
    if industry not in INDUSTRIES or industry != manifest.get("scenario", industry):
        raise ValueError("select a matching --industry internet, finance or ai")
    # Fresh model drafts refer to the original roster's project-local IDs.
    # A sample may limit execution, but must never silently remap those IDs.
    pinned = coordinated and manifest.get("schedule_version") == VERSION
    profiles = read_profiles(args.profile_dir, None if pinned else args.employees)
    active = set(args.active_users or ())
    if pinned and args.seed != manifest.get("seed", 17):
        raise ValueError(
            "Changing the project seed requires new resource-bound schedules"
        )
    if pinned and args.employees:
        if args.employees > len(profiles):
            raise ValueError("Requested more employees than available")
        active = {p["id"] for p in profiles[: args.employees]}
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
    proposals = {}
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
                if coordinated and (
                    "Resources" in row or manifest.get("schedule_version") == VERSION
                ):
                    proposals[user, week, day, index] = row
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
    if coordinated:
        # Historical AI schedules used the name of a container as their head's
        # department. Resolve actual departments first, preserving valid leaders.
        fallback = build_hierarchy(profiles)
        for dept in fallback["departments"]:
            members = {p["id"] for p in dept["members"]}
            team = [p for p in profiles if p["id"] in members]
            recorded = {p.get("head") for p in team if p.get("head") in members}
            head = next(iter(recorded)) if len(recorded) == 1 else dept["leader_id"]
            for p in team:
                p["head"] = head
    company = Company(industry, profiles, args.seed)
    company.resolve_mentions = True
    company.planning_protocols = protocols
    for slot in slots:
        if not coordinated and re.search(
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
    if pinned and any((s.week, s.user) not in company.weekly_goals for s in slots):
        raise ValueError(
            "A project-bound calendar requires a weekly goal for every active employee"
        )
    if coordinated:
        company.department_heads = {p["id"]: p["head"] for p in profiles}
        setup_materials(company)
    if args.resource_file:
        source = json.loads(args.resource_file.read_text(encoding="utf-8"))
        if not isinstance(source, dict) or industry not in source:
            raise ValueError("missing industry in resource file")
        company.add_department_resources(source[industry])
        company.resource_digest = fingerprint(source[industry])
    slots.sort(key=lambda s: (s.ordinal, s.time, s.user, s.index))
    if coordinated:
        if len({(s.user, s.ordinal, s.time) for s in slots}) != len(slots):
            raise ValueError("Conflicting activity times for the same employee")
        if any(
            not context.workday_start <= s.time < context.workday_end for s in slots
        ):
            raise ValueError("Activity outside working hours")
        inputs = {u: employee_inputs(company, u) for u in {k[0] for k in proposals}}
        draft = {}
        for key, row in proposals.items():
            fields = {
                k: row[k]
                for k in ("Activity", "Time", "Resources", "Contact")
                if k in row
            }
            validate_draft(fields, inputs[key[0]], company.people, key[0])
            draft[key] = (tuple(row["Resources"]), row.get("Contact"))
        company.agenda = Agenda(company, slots, draft)
        slots = company.agenda.compile(slots)
        company.resource_digest = fingerprint(
            [asdict(a) for a in company.assets.values()]
        )
        if args.check_plan:
            company.agenda.verify(args.check_plan, slots)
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
    if company.agenda and slot.key in company.agenda.entities.maintenance:
        space.maintain(s)
        return None, None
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
        shared = work_item(company, audience, op, salt=rank, source=slot)
        if shared:
            space.publish(s, audience, surface, shared)
    if company.agenda is None and rank % 5 in (1, 2):
        return item, "request" if rank % 5 == 1 else "follow_up"
    return None, None


def execute_full_activity(
    company, space, output, trace, slot, jobs, args, offline, tape
):
    """Execute one delegated activity on the supplied state, before committing its log."""
    if company.agenda:
        slot = company.agenda.start(slot)
    s = Session(company, slot, output, trace)
    suggestion, medium = ordinary_edit(s, space)
    case = None
    for p in jobs.get(slot.key, ()):
        c = CASES[p.case]
        item = work_item(
            company, p.target, c["operation"], c["condition"], resource=p.resource
        )
        if p.resource and p.resource not in company.agenda.resources_for(slot):
            item = None
        record = dict(
            case=p.case,
            target=p.target.key,
            editor=p.editor.key if p.editor else None,
            scheduled=bool(item),
            trace=trace,
        )
        if p.handoff:
            record["planned_handoff"] = p.handoff
        if p.resource:
            record["resource"] = p.resource
            if not item:
                record["skip_reason"] = "planned_resource_no_longer_eligible"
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
        tool_budget=args.tool_budget,
        output_limit=args.activity_output_limit,
    )
    if company.agenda:
        company.agenda.observe(slot, s.events)
    return s


def simulate(args, *, horizon=False, batch=None):
    company, slots, placements = prepare(args, horizon)
    full = args.recording == "full"
    offline = (
        args.plan_only
        or args.agent_backend == "symbolic"
        or harness_text_backend() == "tinyagent_stub"
    )
    if batch is not None and (
        not full or offline or args.resume_run or not company.agenda
    ):
        raise ValueError(
            "Batch generation requires live, coordinated full recording and its own journal"
        )
    if args.resume_run and (not full or offline):
        raise ValueError("resume requires full model generation")
    if args.activity_token_budget and (not full or offline):
        raise ValueError("activity token accounting requires full model generation")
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
    if args.active_users or summary["employees"] < summary["roster_size"]:
        summary["active_users"] = sorted({s.user for s in slots})
    if args.resource_file or company.agenda:
        summary["resource_digest"] = company.resource_digest
    if company.agenda:
        summary.update(
            schedule_mode="coordinated",
            schedule_version=VERSION,
            calendar_digest=company.agenda.digest(slots),
            entity_plan_digest=company.agenda.entity_digest(slots),
            planning=dict(company.agenda.counts),
        )
        if args.plan_only:
            with (directory / "entity_plan.jsonl").open("xb") as stream:
                stream.writelines(company.agenda.entity_lines(slots))
            summary.update(status="planned", agent_backend=None, agent_model=None)
            with (directory / "agenda.jsonl").open("xb") as stream:
                stream.writelines(company.agenda.lines(slots))
            (directory / "resources.json").write_text(
                encode([asdict(a) for a in company.assets.values()])
            )
            (directory / "manifest.json").write_text(encode(summary) + "\n")
            return directory, summary
    if full:
        summary["tool_budget"] = args.tool_budget
        summary["activity_token_budget"] = args.activity_token_budget
    if full and not offline:
        summary.update(harness_text_provenance(args.agent_model))
        summary["activity_output_limit"] = args.activity_output_limit
    manifest = directory / "manifest.json"
    manifest.write_text(encode(summary))
    jobs = defaultdict(list)
    for p in placements:
        jobs[(p.editor or p.target).key if full else p.target.key].append(p)
    space = Workspace(company)
    try:
        with Output(directory, full) as output:
            if full and company.agenda:
                with (directory / "private/entity_plan.jsonl").open("xb") as stream:
                    stream.writelines(company.agenda.entity_lines(slots))
            tape = None
            if full and not offline:
                provider = harness_text_provenance(args.agent_model)
                provider.update(
                    tool_budget=args.tool_budget,
                    activity_token_budget=args.activity_token_budget,
                    activity_output_limit=args.activity_output_limit,
                )
                if batch is not None:
                    provider["calendar_execution"] = batch.protocol
                    summary.update(
                        calendar_execution=batch.protocol, workers=batch.workers
                    )
                    manifest.write_text(encode(summary))
                key = plan_key(
                    company,
                    slots,
                    placements,
                    provider,
                )
                if batch is not None:
                    output.enter_context(batch.open(directory, key, summary))
                else:
                    tape = Tape(
                        directory,
                        key,
                        args.resume_run,
                        token_budget=args.activity_token_budget,
                    )
                    output.callback(tape.close)
            for _, day in groupby(slots, key=lambda s: s.ordinal):
                company.start_day()
                assessments = defaultdict(list)
                if batch is not None:
                    company, space = batch.day(
                        company, space, list(day), output, jobs, args, assessments
                    )
                    output.finish_day(uid, assessments)
                    batch.day_written(output)
                    continue
                for i, slot in enumerate(day):
                    trace = f"D{slot.ordinal}T{i}"
                    if not full:
                        activity = slot.activity
                        for p in jobs[slot.key]:
                            c = CASES[p.case]
                            item = work_item(
                                company,
                                slot,
                                c["operation"],
                                c["condition"],
                                resource=p.resource,
                            )
                            if not item:
                                raise ValueError(
                                    f"no matching employee activity at {slot.key}"
                                )
                            activity = prose(item)
                        Session(company, slot, output, trace, activity).close()
                        continue
                    s = execute_full_activity(
                        company, space, output, trace, slot, jobs, args, offline, tape
                    )
                    assessments[slot.user].extend(s.close())
                output.finish_day(uid, assessments)
            if full:
                output.finish_placements()
            summary["events"] = output.counter
            if batch is not None:
                summary.update(batch.summary())
            if tape:
                summary["reused_activities"] = tape.reused
        summary["status"] = "completed"
    except BaseException:
        summary["status"] = "failed"
        raise
    finally:
        manifest.write_text(encode(summary) + "\n")
    return directory, summary
