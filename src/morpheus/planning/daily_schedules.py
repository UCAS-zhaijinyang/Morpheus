# ========= Copyright (c) 2026 TTFISH. Licensed under the MIT License. =========
# See the LICENSE file in the project root for the full license text.
#
# SPDX-License-Identifier: MIT
# ==============================================================================

import morpheus.cli.context as config
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from hashlib import sha256
from pathlib import Path

from tqdm import tqdm
from morpheus.model.tinyagent import run_text_prompt
from morpheus.planning import matrix
from morpheus.planning.hierarchy import write_planning_json
from morpheus.planning.workplace import (
    CAPABILITIES,
    VERSION,
    employee_inputs,
    planning_context,
)
from morpheus.planning.agenda import validate_draft
from morpheus.domain.jsonutil import parse_llm_json
from morpheus.domain.schedule import (
    diversify_day_times,
    enforce_daily_schedule_limit,
    planning_source,
)


days = tuple(config.work_days)


def _bounds(inputs):
    if inputs and inputs.get("shared_projects"):
        return 2, 6
    return 1, config.daily_schedule_max_entries


def _draft_source(assignment, inputs):
    shared = bool(inputs.get("shared_projects"))
    version = matrix.VERSION if shared else VERSION
    values = [
        version,
        assignment,
        inputs,
        days,
        config.workday_start,
        config.workday_end,
        2 if shared else config.daily_schedule_target_entries,
        _bounds(inputs)[1],
    ]
    source = planning_source(assignment)
    source.update(
        schedule_version=version,
        draft_digest=sha256(json.dumps(values, sort_keys=True).encode()).hexdigest(),
    )
    if assignment.get("planning_digest"):
        source["planning_digest"] = assignment["planning_digest"]
    return source


def export_weekly_schedule_to_daily(
    init_schedule_dir: str,
    week_id: int,
    employee_id: str,
    id_role_map: dict,
    profile_list: list,
    company=None,
):
    week_dir = os.path.join(init_schedule_dir, f"week_{week_id}")
    os.makedirs(week_dir, exist_ok=True)

    # load the json file
    week_file = os.path.join(
        config.meeting_log_dir, f"meeting_schedule_week_{week_id}.json"
    )
    with open(week_file, "r") as f:
        data = json.load(f)

    assignments = [row for row in data if row["id"] == employee_id]
    if len(assignments) != 1 or str(assignments[0].get("week", week_id)) != str(
        week_id
    ):
        raise ValueError(f"Expected one assignment for {employee_id} in week {week_id}")
    assignment = assignments[0]
    profile_detail = next((p for p in profile_list if p["id"] == employee_id), None)
    if profile_detail is None:
        raise ValueError(f"No profile for employee {employee_id}")
    if company is None:
        company = planning_context(profile_list)
    inputs = employee_inputs(company, employee_id) if company else None
    source = (
        _draft_source(assignment, inputs) if inputs else planning_source(assignment)
    )

    minimum, maximum = _bounds(inputs)
    feedback = ""
    for attempt in range(config.max_attempt):
        # generate the daily plan
        output = generate_daily_plan(
            week_id=week_id,
            profile_detail=profile_detail,
            id_role_map=id_role_map,
            weekly_goal=assignment["detailed_goals"],
            planning_source=source,
            inputs=inputs,
            feedback=feedback,
        )

        try:
            schedule = parse_llm_json(output, expect=dict)
            daily_week_schedule = {day: schedule.get(day, []) for day in days}
            for day, entries in daily_week_schedule.items():
                if not isinstance(entries, list) or not all(
                    isinstance(entry, dict)
                    and entry.get("Time")
                    and entry.get("Activity")
                    for entry in entries
                ):
                    raise ValueError(
                        "Expected activities with Time and Activity, or an empty day"
                    )
                if inputs:
                    if not minimum <= len(entries) <= maximum:
                        raise ValueError(
                            f"Include all working days, each with {minimum} to {maximum} activities"
                        )
                    for block, entry in enumerate(entries, 1):
                        try:
                            validate_draft(entry, inputs, company.people, employee_id)
                        except ValueError as error:
                            raise ValueError(f"{day} block {block}: {error}") from error
                        if (
                            not config.workday_start
                            <= entry["Time"]
                            < config.workday_end
                        ):
                            raise ValueError("Choose a time inside the working day")
                    if len(
                        {entry["Activity"].strip().casefold() for entry in entries}
                    ) != len(entries):
                        raise ValueError(
                            "Give each block a distinct business objective"
                        )
            break
        except (ValueError, TypeError, KeyError) as error:
            feedback = "The last plan was rejected. Revise the whole week. " + str(
                error
            )
            if attempt + 1 == config.max_attempt:
                raise ValueError(
                    f"Incomplete daily schedule for {employee_id}, week {week_id}: {error}"
                ) from error

    daily_week_schedule = enforce_daily_schedule_limit(
        daily_week_schedule,
        maximum,
    )
    for day, entries in daily_week_schedule.items():
        if inputs:
            entries.sort(key=lambda entry: entry["Time"])
        if isinstance(entries, list):
            diversify_day_times(
                entries,
                f"{config.company_id}:{employee_id}:{week_id}:{day}",
                config.company_id,
            )

    for day, entries in daily_week_schedule.items():
        day_file = Path(week_dir) / f"{employee_id}_week_{week_id}_{day}.json"
        write_planning_json(day_file, [{**entry, **source} for entry in entries])


def generate_daily_plan(
    week_id: int,
    profile_detail: dict,
    id_role_map,
    weekly_goal: str | list,
    planning_source: dict | None = None,
    inputs: dict | None = None,
    feedback: str = "",
):
    user = profile_detail["id"]
    agent = f"employee-agent-{user}"
    schema = (
        "Each block needs a Resources list of one to three exact IDs from the supplied "
        "materials. Put the indispensable business record first, then only relevant "
        "supporting sources. State which fact, comparison or decision the employee needs "
        "and the desired deliverable in Activity. Allow independent use of shared records "
        "without scheduling a meeting or asking their maintainer for a reply. "
        "When information is uncertain, allow the reviewer to identify gaps. "
        "Do not include IDs, @mentions, tool syntax, tool sequences, prefilled answers, "
        "claims of work done or unlisted assets in the prose. Use only editable material "
        "for proposed document revisions. If an asynchronous review would help, add "
        "Contact with one colleague ID. The shared calendar separately checks availability "
        "and schedules both sides. The objective must still be useful without a reply. "
        "Use only the keys Time, Activity, Resources and optional Contact."
        if inputs
        else "Return Time and Activity for each block."
    )
    target, maximum = (
        config.daily_schedule_target_entries,
        config.daily_schedule_max_entries,
    )
    if inputs and inputs.get("shared_projects"):
        target, maximum = _bounds(inputs)
        schema += (
            " Choose the number of blocks to fit the actual workload. Include individual "
            "department work and cross-department project work over the week according to "
            "project_profile.assignments and current_stage. A stage spans two weeks and "
            "sets a planning focus only. Use one workspace per block. Keep Resources in "
            "the same project and split work across projects into separate activities. "
            "For a handoff, choose a Contact from that workspace, preferably a named "
            "collaborator. Make the review conditional on delivery. If the material is "
            "missing, leave the joint decision pending and continue independent work. "
            "Do not prescribe a contact, a revision or a handoff for every task."
        )
    system_prompt = (
        f"You are employee planner {agent} for a {profile_detail.get('role', 'team member')} "
        f"in a {config.company_type}. {config.goal} "
        f"Plan the assigned week on {', '.join(days)} between {config.workday_start} "
        f"and {config.workday_end}. Plan {target} to "
        f"{maximum} distinct blocks per working day, with "
        "a different practical objective for each. Use HH:MM for proposed start times. "
        "The planner will space the blocks in proposal order using company working hours. "
        "Start from this employee's weekly goals and role. Carry unfinished work forward "
        "conditionally. Do not assume an earlier task, meeting or approval succeeded. "
        + CAPABILITIES
        + " "
        + schema
        + " Return only a JSON object keyed by weekday "
        "with a list of activity blocks for each day. " + feedback
    )
    payload = dict(
        employee_id=user,
        week=week_id,
        detailed_goals=weekly_goal,
        role=profile_detail.get("role"),
        responsibilities=profile_detail.get("description"),
        preferences=profile_detail.get("personality"),
        **{
            k: v
            for k, v in (planning_source or {}).items()
            if not k.endswith("_digest")
        },
    )
    if inputs:
        contacts = set(id_role_map)
        if inputs.get("shared_projects"):
            # Supply only the current planning window. The next stage is not a
            # prediction that any prior milestone was approved or delivered.
            briefs = {}
            contacts = set(inputs["members"])
            for pid, project in inputs["shared_projects"].items():
                contacts.update(project["members"])
                briefs[pid] = {k: v for k, v in project.items() if k != "stages"}
                briefs[pid]["current_stage"] = matrix.stage(project, week_id)
            inputs = {**inputs, "shared_projects": briefs}
        payload["workplace"] = inputs
        payload["contacts"] = {
            uid: id_role_map[uid] for uid in sorted(contacts) if uid != user
        }
    user_prompt = json.dumps(payload, ensure_ascii=False)

    llm_output = run_text_prompt(system_prompt, user_prompt)
    return llm_output


def _employee_week_ready(
    schedule_dir, week_id, employee_id, company=None, assignment=None
):
    week_dir = Path(schedule_dir) / f"week_{week_id}"
    if company:
        if not assignment:
            return False
        inputs = employee_inputs(company, employee_id)
        source = _draft_source(assignment, inputs)
        minimum, maximum = _bounds(inputs)
    for day in days:
        path = week_dir / f"{employee_id}_week_{week_id}_{day}.json"
        if not path.is_file():
            return False
        if company:
            try:
                rows = json.loads(path.read_text())
            except (OSError, ValueError):
                return False
            if (
                not isinstance(rows, list)
                or not minimum <= len(rows) <= maximum
                or any(
                    not isinstance(row, dict)
                    or any(row.get(k) != v for k, v in source.items())
                    for row in rows
                )
            ):
                return False
            try:
                for row in rows:
                    fields = {
                        k: row[k]
                        for k in ("Time", "Activity", "Resources", "Contact")
                        if k in row
                    }
                    validate_draft(fields, inputs, company.people, employee_id)
                    if not config.workday_start <= row["Time"] < config.workday_end:
                        return False
            except (ValueError, TypeError):
                return False
            if len({row["Time"] for row in rows}) != len(rows) or len(
                {row["Activity"].strip().casefold() for row in rows}
            ) != len(rows):
                return False
    return True


def _generate_employee_week(args):
    export_weekly_schedule_to_daily(*args)
    return args[1], args[2]


if __name__ == "__main__":
    # mkdir of the init_schedule directory
    init_schedule_dir = config.init_schedule_dir
    if not os.path.exists(init_schedule_dir):
        os.makedirs(init_schedule_dir)

    ########################
    # Get the total employee info
    id_role_map = {}
    id_list = []
    profile_list = []

    member_dir = config.profile_output_dir
    for file in os.listdir(member_dir):
        if file.endswith(".jsonc"):
            member_profile_path = os.path.join(member_dir, file)
            with open(member_profile_path, "r") as f:
                member_profile = json.load(f)
            id_role_map[member_profile["id"]] = member_profile[
                "role"
            ]  # add id-role map
            id_list.append(member_profile["id"])
            profile_list.append(member_profile)  # add profile
    ########################

    company = planning_context(profile_list)
    assignments = {}
    if company:
        for week in range(1, config.period + 1):
            path = Path(config.meeting_log_dir) / f"meeting_schedule_week_{week}.json"
            for row in json.loads(path.read_text()):
                assignments[week, row["id"]] = row
    jobs = [
        (init_schedule_dir, week_id, employee_id, id_role_map, profile_list, company)
        for week_id in range(1, config.period + 1)
        for employee_id in id_list
        if not _employee_week_ready(
            init_schedule_dir,
            week_id,
            employee_id,
            company,
            assignments.get((week_id, employee_id)),
        )
    ]
    print(f"Daily schedules remaining: {len(jobs)}")
    failures = []
    with ThreadPoolExecutor(
        max_workers=config.scale_worker_count,
        thread_name_prefix="morpheus-plan",
    ) as executor:
        futures = [executor.submit(_generate_employee_week, job) for job in jobs]
        for future in tqdm(
            as_completed(futures), total=len(futures), desc="Generating daily schedules"
        ):
            try:
                future.result()
            except Exception as error:
                failures.append(str(error))
                print(f"[WARN] Daily schedule failed: {error}")
    if failures:
        print(f"[Error] Daily schedules failed: {len(failures)}")
        sys.exit(1)

    # post check
    # BASH: for i in init_schedule/*; do ls ${i} | wc -l; done
