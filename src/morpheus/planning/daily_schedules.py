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


def _draft_digest(assignment, inputs):
    values = [
        VERSION,
        assignment,
        inputs,
        days,
        config.workday_start,
        config.workday_end,
        config.daily_schedule_target_entries,
        config.daily_schedule_max_entries,
    ]
    return sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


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
    source = planning_source(assignment)
    if company is None:
        company = planning_context(profile_list)
    inputs = employee_inputs(company, employee_id) if company else None
    if inputs:
        source["schedule_version"] = VERSION
        source["draft_digest"] = _draft_digest(assignment, inputs)
        if assignment.get("planning_digest"):
            source["planning_digest"] = assignment["planning_digest"]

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
            for entries in daily_week_schedule.values():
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
                    if not 1 <= len(entries) <= config.daily_schedule_max_entries:
                        raise ValueError(
                            "Include all working days, each within the activity limit"
                        )
                    for entry in entries:
                        validate_draft(entry, inputs, company.people, employee_id)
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
                    f"Incomplete daily schedule for {employee_id}, week {week_id}"
                ) from error

    daily_week_schedule = enforce_daily_schedule_limit(
        daily_week_schedule,
        config.daily_schedule_max_entries,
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
    system_prompt = (
        f"You are employee planner {agent} for a {profile_detail.get('role', 'team member')} "
        f"in a {config.company_type}. {config.goal} "
        f"Plan the assigned week on {', '.join(days)} between {config.workday_start} "
        f"and {config.workday_end}. Aim for {config.daily_schedule_target_entries} to "
        f"{config.daily_schedule_max_entries} distinct blocks per working day, with "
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
        payload["workplace"] = inputs
        payload["contacts"] = {
            uid: id_role_map[uid] for uid in sorted(id_role_map) if uid != user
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
        digest = _draft_digest(assignment, inputs)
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
                or not 1 <= len(rows) <= config.daily_schedule_max_entries
                or any(
                    not isinstance(row, dict)
                    or row.get("schedule_version") != VERSION
                    or row.get("draft_digest") != digest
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
            if len({row["Time"] for row in rows}) != len(rows):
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
