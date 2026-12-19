# ========= Copyright (c) 2026 TTFISH. Licensed under the MIT License. =========
# See the LICENSE file in the project root for the full license text.
#
# SPDX-License-Identifier: MIT
# ==============================================================================
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import morpheus.cli.context as config
from morpheus.model.tinyagent import run_text_prompt
from morpheus.planning.hierarchy import write_planning_json
from morpheus.planning.workplace import VERSION
from morpheus.domain.jsonutil import parse_llm_json


def _planning_groups(directory, member_ids):
    """Each assignment must originate from its department's council-backed plan."""
    path = directory / "hierarchical_meeting_minutes.json"
    if not path.is_file():
        raise ValueError("Missing hierarchical meeting minutes")
    bundle = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(bundle, dict)
        or bundle.get("planning_protocol")
        != "department_head_council_then_department_meetings"
        or not isinstance(bundle.get("head_council"), str)
        or not bundle["head_council"].strip()
        or not isinstance(bundle.get("department_meetings"), dict)
        or not isinstance(bundle.get("hierarchy"), dict)
        or not isinstance(bundle["hierarchy"].get("departments"), list)
    ):
        raise ValueError("Incomplete council or department meeting minutes")

    departments = bundle["hierarchy"]["departments"]
    meetings = bundle["department_meetings"]
    groups = []
    roster = []
    names = []
    for dept in departments:
        name = dept["department"]
        members = [person["id"] for person in dept["members"]]
        text = meetings.get(name)
        if (
            not members
            or dept["leader_id"] not in members
            or not isinstance(text, str)
            or not text.strip()
        ):
            raise ValueError(f"Incomplete meeting or roster for department {name}")
        source = {
            "planning_protocol": bundle["planning_protocol"],
            "department": name,
            "department_head": dept["leader_id"],
        }
        if bundle.get("planning_digest"):
            source["planning_digest"] = bundle["planning_digest"]
        groups.append((source, members, text))
        roster.extend(members)
        names.append(name)
    if sorted(names) != sorted(meetings) or sorted(roster) != sorted(member_ids):
        raise ValueError(
            "Department meetings and rosters must cover each employee exactly once"
        )
    return groups


def _requires_assignment(directory):
    manifest = directory.parent / "scenario_manifest.json"
    return (
        manifest.is_file()
        and json.loads(manifest.read_text()).get("schedule_version") == VERSION
    )


def _week_goals(minutes, roles, week_id, *, required=False):
    coverage = (
        "Extract at least one stated assignment per member. Never invent missing work. "
        if required
        else "For a member with no assignments that week, use an empty list. "
    )
    prompt = (
        f"Extract the assignments for week {week_id} from these meeting minutes. "
        f"The employees in this meeting and their roles are {roles}. "
        "Return a JSON array with exactly one record per listed employee. Each record "
        "has week (the week number), id (employee ID) and detailed_goals (a list of assigned goals). "
        f"{coverage}"
        "Preserve the assigned tasks and dependencies for this week."
    )
    for attempt in range(config.max_attempt):
        reply = run_text_prompt(prompt, minutes)
        try:
            records = parse_llm_json(reply, expect=list)
            goals = {}
            for record in records:
                member = record["id"]
                items = record["detailed_goals"]
                if (
                    str(record["week"]) != str(week_id)
                    or member not in roles
                    or member in goals
                    or not isinstance(items, list)
                    or (required and not items)
                    or not all(isinstance(item, str) and item.strip() for item in items)
                ):
                    raise ValueError("wrong week, employee, or goal list")
                goals[member] = items
            if goals.keys() != roles.keys():
                raise ValueError("missing employee goals")
            return goals
        except (TypeError, KeyError, ValueError) as error:
            if attempt + 1 == config.max_attempt:
                raise ValueError(
                    f"Could not extract assignments for week {week_id}, {list(roles)}"
                ) from error


def summarize_weekly_schedule(
    meeting_log_dir: str, id_list, id_role_map: dict, week_id: int
):
    """Extract each department's goals from its own meeting before publishing the week."""
    directory = Path(meeting_log_dir)
    if not id_list or len(set(id_list)) != len(id_list):
        raise ValueError("A nonempty roster of unique employee IDs is required")
    result = {}
    for source, members, minutes in _planning_groups(directory, id_list):
        goals = _week_goals(
            minutes,
            {member: id_role_map[member] for member in members},
            week_id,
            required=_requires_assignment(directory),
        )
        for member in members:
            result[member] = {
                "week": week_id,
                "id": member,
                "detailed_goals": goals[member],
                **source,
            }
    write_planning_json(
        directory / f"meeting_schedule_week_{week_id}.json",
        [result[i] for i in id_list],
    )


def _week_ready(path: Path, id_list) -> bool:
    if not path.is_file():
        return False
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(rows, list) or len(rows) != len(id_list):
        return False
    if _requires_assignment(path.parent) and any(
        not isinstance(row, dict)
        or not isinstance(row.get("detailed_goals"), list)
        or not row["detailed_goals"]
        or not all(isinstance(v, str) and v.strip() for v in row["detailed_goals"])
        for row in rows
    ):
        return False
    try:
        groups = _planning_groups(path.parent, id_list)
    except (OSError, KeyError, TypeError, ValueError):
        return False
    sources = {user: source for source, members, _ in groups for user in members}
    return {r.get("id") for r in rows if isinstance(r, dict)} == set(id_list) and all(
        all(row.get(k) == v for k, v in sources[row["id"]].items()) for row in rows
    )


def _summarize_week(job):
    meeting_log_dir, id_list, id_role_map, week_id = job
    summarize_weekly_schedule(meeting_log_dir, id_list, id_role_map, week_id)
    return week_id


if __name__ == "__main__":
    ########################
    # Get the total employee info
    id_role_map = {}
    id_list = []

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
    ########################

    jobs = []
    for week_id in range(1, config.period + 1):
        week_file = (
            Path(config.meeting_log_dir) / f"meeting_schedule_week_{week_id}.json"
        )
        if _week_ready(week_file, id_list):
            print(f"[WARNING] Weekly goals already exist for week {week_id}.")
            continue
        jobs.append((config.meeting_log_dir, id_list, id_role_map, week_id))
    failures = []
    with ThreadPoolExecutor(
        max_workers=config.scale_worker_count,
        thread_name_prefix="morpheus-summary",
    ) as executor:
        futures = [executor.submit(_summarize_week, job) for job in jobs]
        for future in as_completed(futures):
            try:
                print(f"### Summarized schedule for week {future.result()} ###")
            except Exception as error:
                failures.append(str(error))
                print(f"[WARN] Weekly goal summary failed: {error}")
    if failures:
        print(f"[Error] Weekly goal summaries failed: {len(failures)}")
        sys.exit(1)
