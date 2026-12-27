# ========= Copyright (c) 2026 TTFISH. Licensed under the MIT License. =========
# See the LICENSE file in the project root for the full license text.
#
# SPDX-License-Identifier: MIT
# ==============================================================================
import os
import json
from pathlib import Path

import morpheus.cli.context as config
from morpheus.model.tinyagent import run_text_prompt


def _organization_errors(data, employee_number: int) -> list[str]:
    """Return why a generated role tree cannot staff the requested company."""

    if not isinstance(data, dict):
        return ["organization profile must be a JSON object"]
    departments = []
    abbrs = []
    invalid = False

    def visit(node):
        nonlocal invalid
        if isinstance(node, dict):
            roles = node.get("roles")
            if isinstance(roles, list):
                count = 0
                for role in roles:
                    if not isinstance(role, dict):
                        invalid = True
                        continue
                    abbr = str(role.get("abbr") or "").strip()
                    try:
                        number = int(role.get("count", 0))
                    except (TypeError, ValueError):
                        number = 0
                    if number < 1 or not abbr or not str(role.get("role_name") or "").strip():
                        invalid = True
                        continue
                    count += number
                    abbrs.append(abbr)
                if count:
                    departments.append(count)
            for key, value in node.items():
                if key != "roles":
                    visit(value)
        elif isinstance(node, list):
            for item in node:
                visit(item)

    visit(data)
    errors = []
    if invalid:
        errors.append("every role needs a role_name, a unique abbr, and a positive count")
    total = sum(departments)
    if total != employee_number:
        errors.append(f"role counts sum to {total}, required {employee_number}")
    if len(abbrs) != len(set(abbrs)):
        errors.append("role abbreviations must be unique")
    if len(departments) < 6:
        errors.append(f"need at least 6 departments, found {len(departments)}")
    if any(count > 18 for count in departments):
        errors.append("no department may contain more than 18 employees")
    return errors


def _parse_json_object(text: str):
    value = str(text or "")
    if "```json" in value:
        value = value.replace("```json", "").replace("```", "").strip()
    start = value.find("{")
    end = value.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("no JSON object")
    return json.loads(value[start : end + 1])


def _department_counts(data) -> list[int]:
    counts = []

    def visit(node):
        if isinstance(node, dict):
            roles = node.get("roles")
            if isinstance(roles, list):
                total = 0
                for role in roles:
                    if not isinstance(role, dict):
                        continue
                    try:
                        number = int(role.get("count", 0))
                    except (TypeError, ValueError):
                        number = 0
                    if number >= 1 and str(role.get("abbr") or "").strip() and str(role.get("role_name") or "").strip():
                        total += number
                if total:
                    counts.append(total)
            for key, value in node.items():
                if key != "roles":
                    visit(value)
        elif isinstance(node, list):
            for item in node:
                visit(item)

    visit(data)
    return counts


def _headcount_errors(plan, employee_number: int) -> list[str]:
    if not isinstance(plan, dict):
        return ["headcount plan must be a JSON object"]
    rows = plan.get("departments")
    if not isinstance(rows, list):
        return ["departments must be a list"]
    errors = []
    names = []
    counts = []
    for row in rows:
        if not isinstance(row, dict) or not str(row.get("name") or "").strip():
            errors.append("each department needs a name")
            continue
        try:
            count = int(row.get("headcount"))
        except (TypeError, ValueError):
            errors.append(f"{row.get('name')}: headcount must be an integer")
            continue
        if not 8 <= count <= 18:
            errors.append(f"{row.get('name')}: headcount {count} is outside 8-18")
        names.append(str(row["name"]).strip())
        counts.append(count)
    if len(names) < 6:
        errors.append(f"need at least 6 departments, found {len(names)}")
    if len(set(names)) != len(names):
        errors.append("department names must be unique")
    total = sum(counts)
    if total != employee_number:
        errors.append(f"headcounts {counts} sum to {total}, required {employee_number}")
    declared = plan.get("headcount_total")
    if declared != employee_number:
        errors.append(f"headcount_total must be {employee_number}")
    return errors


def _scenario_departments():
    """Use the same business areas as the project resources in new experiment trees."""
    path = Path(config.profile_output_dir).parent / "scenario_manifest.json"
    if not path.is_file():
        return ()
    from morpheus.planning.workplace import CATALOG, VERSION
    from morpheus.planning import matrix

    manifest = json.loads(path.read_text())
    if manifest.get("schedule_version") not in (VERSION, *matrix.VERSIONS):
        return ()
    return tuple(CATALOG[manifest["scenario"]])


def _generate_headcount_plan(departments=()) -> dict:
    system_prompt = """Return only a JSON object.
Design the departments for this company and choose their headcounts yourself.
Use 6 to 10 departments. Each headcount must be an integer from 8 to 18.
Add the headcounts yourself and put that sum in headcount_total.
headcount_total must equal the requested company size.
Do not include employees, roles, or responsibilities.
The example below only shows the JSON shape. Choose department names and headcounts for the requested company, and make the numbers add up exactly.
{"departments":[{"name":"engineering","headcount":16},{"name":"operations","headcount":14}],"headcount_total":30}"""
    user_prompt = f"""Company type: {config.company_type}
Company goal: {config.goal}
Company size: {config.employee_number}
Duration: {config.period} weeks
Return the headcount plan now."""

    if departments:
        system_prompt = (
            "Allocate the requested company size among these existing departments. "
            "Use every exact department name once. Assign 8 to 18 people per department. "
            "Return only JSON with departments (an array of name and integer headcount) "
            "and headcount_total (the requested size). Departments: "
            + json.dumps(departments)
        )
    feedback = ""
    for attempt in range(max(config.max_attempt, 8)):
        prompt = user_prompt if not feedback else f"{user_prompt}\n\nRejected: {feedback}\nReturn the full corrected JSON only."
        try:
            plan = _parse_json_object(run_text_prompt(system_prompt, prompt))
            errors = _headcount_errors(plan, config.employee_number)
            if not errors and departments and {d["name"] for d in plan["departments"]} != set(departments):
                errors.append("Use all the supplied department names exactly once")
            if errors:
                raise ValueError("; ".join(errors))
            return {
                "departments": [
                    {"name": str(row["name"]).strip(), "headcount": int(row["headcount"])}
                    for row in plan["departments"]
                ],
                "headcount_total": config.employee_number,
            }
        except RuntimeError as error:
            print("[WARN] Headcount plan request failed:", error, "Retrying...")
            if attempt + 1 == max(config.max_attempt, 8):
                raise
        except (ValueError, json.JSONDecodeError, KeyError, TypeError) as error:
            feedback = str(error)
            print("[WARN] Headcount plan rejected:", error, "Retrying...")
            if attempt + 1 == max(config.max_attempt, 8):
                raise
    raise RuntimeError("Headcount plan was not generated")


def generate_company_profile():
    json_path = config.company_config_path

    # check whether the json_path exists
    if os.path.exists(json_path):
        try:
            with open(json_path, "r", encoding="utf-8") as handle:
                existing = json.load(handle)
            if not _organization_errors(existing, config.employee_number):
                print(f"[WARNING] The team json {json_path} already exists.")
                return
            print(f"[WARNING] Existing team json at {json_path} does not match the roster. Regenerating.")
        except (OSError, json.JSONDecodeError):
            print(f"[WARNING] Existing team json at {json_path} is unreadable. Regenerating.")

    feedback = ""
    data = None
    departments = _scenario_departments()
    allocation = _generate_headcount_plan(departments)
    headcount_plan = json.dumps(allocation, ensure_ascii=False)
    for attempt in range(max(config.max_attempt, 8)):
        system_prompt = """"You are an expert project and team planner.
                                The user will provide you with the company size (employee number) and the project goal to finish within a certain time.
                                You will help in generating the role profile for the company/institution to achieve the goal.
                                You should include the roles of the team, the number of employees for each role, and whether these roles are outsourced.
                                Then you should include the responsibilities for each role in the company. Here is one example:\n\n
                                The goal of the company is to construct a Third-person shooter game from the beginning.
                                The size of the company is 15 people. The duration is one month. The role profile is as follows:\n\n
                                ```json\n{\n    \"core_development_team\": {\n        \"programming_team\": {\n          \"roles\": [\n            {\n              \"role_name\": \"Lead Programmer\",\n              \"abbr\": \"lpro\",\n              \"count\": 1,\n              \"outsource\": 0,\n              \"responsibilities\": [\n                \"Design core technical architecture\",\n                \"Implement game logic/physics engine\",\n                \"Optimize network synchronization\"\n              ]\n            },\n            {\n              \"role_name\": \"Client Developers\",\n              \"abbr\": \"cdev\",\n              \"count\": 3,\n              \"outsource\": 0,\n              \"responsibilities\": [\n                \"Third-person camera controller\",\n                \"Character animation system\",\n                \"Weapon mechanics & ballistics\"\n              ]\n            },\n            {\n              \"role_name\": \"Server Developer\",\n              \"abbr\": \"sdev\",\n              \"count\": 1,\n              \"outsource\": 0,\n              \"responsibilities\": [\n                \"Multiplayer matchmaking system\",\n                \"Anti-cheat implementation\",\n                \"Cloud data management\"\n              ]\n            },\n            {\n              \"role_name\": \"Tools Developer\",\n              \"abbr\": \"tdev\",\n              \"count\": 1,\n              \"outsource\": 0,\n              \"responsibilities\": [\n                \"Build pipeline automation tools\",\n                \"Create level editor extensions\",\n                \"Asset import pipeline optimization\"\n              ]\n            }\n          ]\n        },\n        \"design_team\": {\n          \"roles\": [\n            {\n              \"role_name\": \"Lead Game Designer\",\n              \"abbr\": \"ldes\",\n              \"count\": 1,\n              \"outsource\": 0,\n              \"responsibilities\": [\n                \"Core gameplay loop design\",\n                \"Combat system balancing\",\n                \"Cross-department coordination\"\n              ]\n            },\n            {\n              \"role_name\": \"Systems Designer\",\n              \"abbr\": \"sdes\",\n              \"count\": 2,\n              \"outsource\": 0,\n              \"responsibilities\": [\n                \"Cover system implementation\",\n                \"Enemy AI behavior trees\",\n                \"Progression system tuning\"\n              ]\n            },\n            {\n              \"role_name\": \"Narrative Designer\",\n              \"abbr\": \"ndes\",\n              \"count\": 1,\n              \"outsource\": 0,\n              \"responsibilities\": [\n                \"Worldbuilding documentation\",\n                \"Scriptwriting & dialogue\",\n                \"Lore integration with art assets\"\n              ]\n            }\n          ]\n        },\n        \"art_team\": {\n          \"roles\": [\n            {\n              \"role_name\": \"Concept Artist\",\n              \"abbr\": \"cart\",\n              \"count\": 1,\n              \"outsource\": 0,\n              \"responsibilities\": [\n                \"Character/enemy concept art\",\n                \"Environment keyframe illustrations\",\n                \"Art style guidelines\"\n              ]\n            },\n            {\n              \"role_name\": \"3D Modeler/Animator\",\n              \"abbr\": \"3dmod\",\n              \"count\": 2,\n              \"outsource\": 0,\n              \"responsibilities\": [\n                \"High-poly asset modeling\",\n                \"Rigging & skinning\",\n                \"Third-person locomotion cycles\"\n              ]\n            },\n            {\n              \"role_name\": \"Technical Artist\",\n              \"abbr\": \"tart\",\n              \"count\": 1,\n              \"outsource\": 0,\n              \"responsibilities\": [\n                \"Shader graph development\",\n                \"Render pipeline optimization\",\n                \"Physics-driven destruction FX\"\n              ]\n            },\n            {\n              \"role_name\": \"UI/UX Designer\",\n              \"abbr\": \"uiux\",\n              \"count\": 1,\n              \"outsource\": 0,\n              \"responsibilities\": [\n                \"HUD layout design\",\n                \"Cross-platform input mapping\",\n                \"Diegetic interface integration\"\n              ]\n            }\n          ]\n        }\n      },\n      \"support_teams\": {\n        \"roles\": [\n          {\n            \"role_name\": \"Audio Engineer\",\n            \"abbr\": \"aud\",\n            \"count\": 1,\n            \"outsource\": 1,\n            \"responsibilities\": [\n              \"Weapon SFX design\",\n              \"Dynamic music system\",\n              \"Spatial audio implementation\"\n            ]\n          },\n          {\n            \"role_name\": \"QA Testers\",\n            \"abbr\": \"qtest\",\n            \"count\": 2,\n            \"outsource\": 1,\n            \"responsibilities\": [\n              \"Combat feel iteration\",\n              \"Camera collision testing\",\n              \"Multiplayer stress tests\"\n            ]\n          },\n          {\n            \"role_name\": \"Producer\",\n            \"abbr\": \"prod\",\n            \"count\": 1,\n            \"outsource\": 0,\n            \"responsibilities\": [\n              \"Agile sprint planning\",\n              \"Resource dependency mapping\",\n              \"Risk mitigation strategies\"\n            ]\n          },\n          {\n            \"role_name\": \"Build Engineer\",\n            \"abbr\": \"being\",\n            \"count\": 1,\n            \"outsource\": 0,\n            \"responsibilities\": [\n              \"CI/CD pipeline management\",\n              \"Asset bundle optimization\",\n              \"Version control governance\"\n            ]\n          }\n        ]\n      }\n    }\n```\nNow you will take the input company size and the task goal from the user, and return only the JSON format of the role profile for the company."
        """
        if departments:
            system_prompt = (
                "Staff this simulated company. Return only a JSON object with one key, "
                "departments. Each item must have the allocated name and a roles array. "
                "Each role needs role_name, unique lowercase abbr, positive integer count, "
                "outsource (0 or 1), and a list of responsibilities. Give each department "
                "one identifiable head and preserve the exact department allocations."
            )
        user_prompt = f"""The goal of your cooperation {config.company_type} is to {config.goal} \n\n
                            The size of the company is {config.employee_number}, and the duration is {config.period} weeks.
                            Use at least 6 departments. Each department's role counts must sum to at most 18 employees.
                            All role counts together must equal exactly {config.employee_number}.
                            Every abbr must be unique, lowercase, and at most 8 characters.
                            The department headcounts below were generated for this company. Preserve them exactly.
                            Each department's role counts must sum to that department's headcount, and the grand total must stay {config.employee_number}.
                            Do not add, remove, or renumber employees to force the total.
                            Generated headcount plan:
                            {headcount_plan}
                            {feedback}
                        """
        try:
            llm_output = run_text_prompt(system_prompt, user_prompt)
        except RuntimeError as error:
            print("[WARN] Model request failed:", error, "Retrying...")
            if attempt == max(config.max_attempt, 8) - 1:
                raise
            continue
        json_str = llm_output
        if "```json" in json_str:
            json_str = json_str.replace("```json", "").replace("```", "").strip()
        start = json_str.find("{")
        end = json_str.rfind("}")
        if start != -1 and end > start:
            json_str = json_str[start : end + 1]

        try:
            data = json.loads(json_str)
            errors = _organization_errors(data, config.employee_number)
            expected = {row["name"]: row["headcount"] for row in allocation["departments"]}
            if departments:
                actual_counts = {
                    row["name"]: sum(int(role["count"]) for role in row["roles"])
                    for row in data["departments"]
                }
                if actual_counts != expected:
                    errors.append("Keep the assigned headcount for each named department")
            planned = sorted(expected.values())
            actual = sorted(_department_counts(data))
            if planned != actual:
                errors.append(
                    f"department totals {actual} do not match the generated headcount plan {planned}"
                )
            if errors:
                raise ValueError("; ".join(errors))
            break
        except Exception as e:
            feedback = f"The previous draft was rejected: {e}. Return a corrected JSON object only."
            print("[WARN] Error parsing JSON:", e, "Retrying...")
            data = None
            if attempt == max(config.max_attempt, 8) - 1:
                print("[Error] Max attempts reached. Exiting.")
                print(f"### Errored JSON ### : {json_str}")
                raise e

    # save the JSON to output/meeting_schedule.json
    os.makedirs(os.path.dirname(json_path), exist_ok=True)
    with open(os.path.join(os.path.dirname(json_path), "headcount_plan.json"), "w", encoding="utf-8") as handle:
        handle.write(headcount_plan)
        handle.write("\n")
    with open(os.path.join(json_path), "w") as f:
        json.dump(data, f, indent=4)


if __name__ == "__main__":
    generate_company_profile()
