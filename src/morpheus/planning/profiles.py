# ========= Copyright (c) 2026 TTFISH. Licensed under the MIT License. =========
# See the LICENSE file in the project root for the full license text.
#
# SPDX-License-Identifier: MIT
# ==============================================================================

from pathlib import Path
import json
import morpheus.cli.context as config
import os
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed

import tqdm

from morpheus.model.tinyagent import run_text_prompt
from morpheus.domain.jsonutil import parse_llm_json
from morpheus.planning.hierarchy import load_role_department_map, write_planning_json


def get_member_profile(role, id, ip, existing_profiles, department=None, duties=()):
    """Let the model describe the person while the roster fixes the job."""
    names = [row["name"] for row in existing_profiles]
    taken = {name.strip().casefold() for name in names}
    system = (
        "Create one fictional employee for the supplied position. Return a JSON "
        "object with name (a distinct full name), age (integer 22 to 65), mbti, "
        "description, personality and interests. All fields except age are strings. "
        "Describe specific daily responsibilities and realistic collaboration habits "
        "in this department. Vary backgrounds and working styles, including for "
        "colleagues in the same role. Keep each description to two sentences. "
        "Use the roster only to avoid repeating a name. Omit accounts and credentials."
    )
    request = dict(
        company=config.company_type,
        goal=config.goal,
        department=department,
        role=role,
        responsibilities=duties,
        employee_id=id,
        names_in_use=names,
    )
    for attempt in range(config.max_attempt):
        reply = run_text_prompt(system, json.dumps(request, ensure_ascii=False))
        try:
            row = parse_llm_json(reply.replace("```jsonc", "```json"), expect=dict)
            fields = ("name", "mbti", "description", "personality")
            if not all(isinstance(row.get(k), str) and row[k].strip() for k in fields):
                raise ValueError("Fill every required text field.")
            age = row.get("age")
            if isinstance(age, str) and age.strip().isdigit():
                age = int(age.strip())
            if type(age) is not int or not 22 <= age <= 65:
                raise ValueError("Choose an integer age from 22 to 65.")
            if row["name"].strip().casefold() in taken:
                raise ValueError(
                    "Choose another full name that is absent from names_in_use."
                )
            person = {k: row[k].strip() for k in fields}
            if isinstance(row.get("interests"), str):
                person["interests"] = row["interests"].strip()
            person.update(id=id, ip=f"10.0.0.{ip}", age=age, role=role)
            if department:
                person["department"] = department
            return person
        except (ValueError, TypeError) as error:
            request["correction"] = str(error)[:200]
            if attempt + 1 == config.max_attempt:
                raise RuntimeError(f"Profile generation failed for {id}") from error


def extract_roles(data):
    roles = []
    if isinstance(data, dict):
        for key, value in data.items():
            if key == "roles" and isinstance(value, list):
                roles.extend(value)
            else:
                roles.extend(extract_roles(value))
    elif isinstance(data, list):
        for item in data:
            roles.extend(extract_roles(item))
    return roles


def _generate_profile(job):
    return job[1], get_member_profile(*job)


def _write_profile(member_id: str, profile: dict) -> None:
    write_planning_json(Path(config.profile_output_dir) / f"{member_id}.jsonc", profile)


if __name__ == "__main__":
    ip_start = 10
    existing_profiles = []

    # load the company config
    with open(config.company_config_path, "r") as f:
        company_config = json.load(f)

    # create the profile output directory
    if not os.path.exists(config.profile_output_dir):
        os.makedirs(config.profile_output_dir)

    # for each roles:
    all_roles = extract_roles(company_config)
    departments = load_role_department_map(config.company_config_path)

    jobs = []
    for role in all_roles:
        for i in range(role["count"]):
            jobs.append(
                (
                    role["role_name"],
                    f"{role['abbr']}-{i + 1}",
                    ip_start,
                    departments.get(role["abbr"]),
                    role.get("responsibilities", []),
                )
            )
            ip_start += 1

    pending = []
    for job in jobs:
        member_id = job[1]
        path = f"{config.profile_output_dir}/{member_id}.jsonc"
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as handle:
                existing_profiles.append(json.load(handle))
        else:
            pending.append(job)

    # Keep parallelism for throughput while refreshing the context between
    # batches.  A single snapshot for all workers makes every profile see the
    # same empty company and often produces repeated names and personalities.
    failures = []
    batch_size = max(1, config.scale_worker_count)
    with ThreadPoolExecutor(
        max_workers=config.scale_worker_count,
        thread_name_prefix="morpheus-profile",
    ) as executor:
        for start in range(0, len(pending), batch_size):
            batch = pending[start : start + batch_size]
            context = list(existing_profiles)
            futures = {
                executor.submit(_generate_profile, (*job[:3], context, *job[3:])): job
                for job in batch
            }
            for future in tqdm.tqdm(
                as_completed(futures), total=len(futures), desc="Generating profiles"
            ):
                try:
                    member_id, member_profile = future.result()
                    # Parallel drafts share one roster snapshot. Retry only a collision.
                    if any(
                        p["name"].strip().casefold()
                        == member_profile["name"].casefold()
                        for p in existing_profiles
                    ):
                        job = futures[future]
                        member_profile = get_member_profile(
                            *job[:3], existing_profiles, *job[3:]
                        )
                except Exception as error:
                    failures.append(str(error))
                    print(f"[WARN] Profile generation failed: {error}")
                    continue
                existing_profiles.append(member_profile)
                _write_profile(member_id, member_profile)

    if len(existing_profiles) != len(jobs):
        print(f"[Error] Profiles incomplete: {len(existing_profiles)}/{len(jobs)}")
        sys.exit(1)
