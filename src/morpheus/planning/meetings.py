"""Hierarchical organization planning on top of TinyAgent."""

from __future__ import annotations

from hashlib import sha256
import json
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import morpheus.cli.context as config
from morpheus.model.planning import run_planning_task
from morpheus.planning.workplace import department_inputs, planning_context
from morpheus.planning.hierarchy import (
    build_hierarchy,
    department_task_prompt,
    load_role_department_map,
    manager_task_prompt,
    write_planning_json,
)


def _load_profiles(
    member_dir: str,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    profiles: list[dict[str, Any]] = []
    profile_by_id: dict[str, dict[str, Any]] = {}
    for filename in sorted(os.listdir(member_dir)):
        if not filename.endswith(".jsonc"):
            continue
        with open(os.path.join(member_dir, filename), "r", encoding="utf-8") as handle:
            profile = json.load(handle)
        profiles.append(profile)
        profile_by_id[profile["id"]] = profile
    return profiles, profile_by_id


def _participant_context(
    member_ids: list[str], profile_by_id: dict[str, dict[str, Any]]
) -> str:
    rows = []
    for member_id in member_ids:
        profile = profile_by_id[member_id]
        rows.append(
            " | ".join(
                [
                    f"id={profile.get('id', member_id)}",
                    f"name={profile.get('name', '')}",
                    f"role={profile.get('role', '')}",
                    f"responsibilities={profile.get('description', '')}",
                ]
            )
        )
    return "\n".join(rows)


def _cached_stage_answer(log_dir: str, stage_name: str, digest: str) -> str | None:
    path = os.path.join(
        log_dir, stage_name, f"{stage_name}_meeting_detailed_actions.log"
    )
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    marker = "\n\n[tool_agent]\n"
    if marker not in text or not text.startswith(f"[input {digest}]\n"):
        return None
    answer = text.split(marker, 1)[1].strip()
    return answer or None


def _run_meeting_stage(
    prompt: str,
    *,
    participants: str,
    log_dir: str,
    stage_name: str,
) -> str:
    digest = sha256(json.dumps([prompt, participants]).encode()).hexdigest()
    cached = _cached_stage_answer(log_dir, stage_name, digest)
    if cached:
        print(f"[WARNING] Reusing meeting stage {stage_name}.")
        return cached
    stage_dir = os.path.join(log_dir, stage_name)
    os.makedirs(stage_dir, exist_ok=True)
    result = run_planning_task(prompt, role_context=participants)
    with open(
        os.path.join(stage_dir, f"{stage_name}_meeting_detailed_actions.log"),
        "w",
        encoding="utf-8",
    ) as handle:
        handle.write(f"[input {digest}]\n[human_planner]\n")
        handle.write(result.planner_response)
        handle.write("\n\n[tool_agent]\n")
        handle.write(result.answer)
        handle.write("\n")
    return result.answer


def _run_department_stage(job):
    department, council_result, period, goal, profile_by_id, log_dir, index, company = (
        job
    )
    member_ids = [member["id"] for member in department["members"]]
    result = _run_meeting_stage(
        department_task_prompt(department, council_result, period, goal)
        + (
            "\n" + department_inputs(company, department["department"])
            if company
            else ""
        ),
        participants=_participant_context(member_ids, profile_by_id),
        log_dir=log_dir,
        stage_name=f"department_{index}",
    )
    return department["department"], result


def run_hierarchical_weekly_plan(member_dir: str):
    """Coordinate the department heads before each department plans its work."""
    log_dir = config.meeting_log_dir
    profiles, profile_by_id = _load_profiles(member_dir)
    hierarchy = build_hierarchy(
        profiles,
        load_role_department_map(config.company_config_path),
    )
    company = planning_context(profiles, hierarchy)
    brief = department_inputs(company) if company else ""
    digest = sha256(
        json.dumps(
            [hierarchy, profiles, config.period, config.goal, brief], sort_keys=True
        ).encode()
    ).hexdigest()
    minutes_path = os.path.join(log_dir, "hierarchical_meeting_minutes.json")
    if os.path.exists(minutes_path):
        try:
            with open(minutes_path, encoding="utf-8") as handle:
                existing = json.load(handle)
            meetings = existing.get("department_meetings")
            if (
                existing.get("planning_digest") == digest
                and existing.get("hierarchy") == hierarchy
                and meetings
            ):
                print(f"[WARNING] Meeting minutes already exist at {minutes_path}.")
                return existing
        except (OSError, json.JSONDecodeError, AttributeError, TypeError):
            pass
    os.makedirs(log_dir, exist_ok=True)

    leader_ids = [item["leader_id"] for item in hierarchy.get("departments", [])]
    council_result = _run_meeting_stage(
        manager_task_prompt(hierarchy, config.period, config.goal) + brief,
        participants=_participant_context(leader_ids, profile_by_id),
        log_dir=log_dir,
        stage_name="head_council",
    )

    department_results: dict[str, str] = {}
    jobs = [
        (
            department,
            council_result,
            config.period,
            config.goal,
            profile_by_id,
            log_dir,
            index,
            company,
        )
        for index, department in enumerate(hierarchy.get("departments", []), start=1)
    ]
    with ThreadPoolExecutor(
        max_workers=config.scale_worker_count,
        thread_name_prefix="morpheus-department",
    ) as executor:
        futures = [executor.submit(_run_department_stage, job) for job in jobs]
        for future in as_completed(futures):
            department, result = future.result()
            department_results[department] = result

    bundle = {
        "planning_digest": digest,
        "planning_protocol": "department_head_council_then_department_meetings",
        "harness": "tinyagent",
        "hierarchy": hierarchy,
        "head_council": council_result,
        "department_meetings": department_results,
    }
    write_planning_json(Path(log_dir) / "hierarchy.json", hierarchy)
    write_planning_json(Path(minutes_path), bundle)
    return bundle
