#!/usr/bin/env python3
"""Move flat src modules into the morpheus package and leave compatibility shims."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"

MOVES = {
    "schedule_constraints.py": "morpheus/domain/schedule.py",
    "scenario_catalog.py": "morpheus/domain/scenario.py",
    "behavior_router.py": "morpheus/domain/router.py",
    "json_utils.py": "morpheus/domain/jsonutil.py",
    "organization_profile_generation.py": "morpheus/planning/organization.py",
    "profile_generation.py": "morpheus/planning/profiles.py",
    "hierarchical_planning.py": "morpheus/planning/hierarchy.py",
    "hierarchical_meeting.py": "morpheus/planning/meetings.py",
    "department_goal_coordination.py": "morpheus/planning/department_goals.py",
    "weekly_goal_distribution.py": "morpheus/planning/weekly_goals.py",
    "daily_schedule_generation.py": "morpheus/planning/daily_schedules.py",
    "agent_registry.py": "morpheus/planning/registry.py",
    "employee_agent_runtime.py": "morpheus/simulation/activity.py",
    "enterprise_harness.py": "morpheus/simulation/harness.py",
    "enterprise_retrieval.py": "morpheus/simulation/retrieval.py",
    "simulated_decision.py": "morpheus/simulation/decision.py",
    "class_replay.py": "morpheus/simulation/class_replay.py",
    "rag_service.py": "morpheus/simulation/rag_service.py",
    "tiny_rag_tool.py": "morpheus/simulation/tiny_rag.py",
    "harness_runner.py": "morpheus/simulation/walk.py",
    "csv_exports.py": "morpheus/recording/csv_export.py",
    "person_day_dataset.py": "morpheus/recording/person_day.py",
    "person_day_inputs.py": "morpheus/recording/person_day_inputs.py",
    "trajectory_recording.py": "morpheus/recording/projection.py",
    "trajectory_schema.py": "morpheus/recording/schema.py",
    "audit_log.py": "morpheus/recording/audit_log.py",
    "tinyagent_audit.py": "morpheus/recording/tinyagent_audit.py",
    "tinyagent_runtime.py": "morpheus/model/tinyagent.py",
    "foundation_model.py": "morpheus/model/text.py",
    "tinyagent_planning.py": "morpheus/model/planning.py",
    "deepseek_search.py": "morpheus/model/search.py",
    "deepseek_runtime.py": "morpheus/model/compat.py",
    "config.py": "morpheus/cli/context.py",
}

MODULES = {Path(src).stem: "morpheus." + dest[:-3].replace("/", ".") for src, dest in MOVES.items()}


def rewrite(text: str) -> str:
    lines = []
    for line in text.splitlines(keepends=True):
        body = line.lstrip()
        indent = line[: len(line) - len(body)]
        imported = re.match(r"import\s+([\w.]+)(\s+as\s+\w+)?\s*(#.*)?$", body.strip())
        if imported and not body.strip().startswith("#"):
            module, alias, comment = imported.groups()
            root = module.split(".", 1)[0]
            if root in MODULES:
                renamed = MODULES[root] + module[len(root):]
                alias = alias or f" as {root}"
                comment = f" {comment}" if comment else ""
                newline = "\n" if line.endswith("\n") else ""
                lines.append(f"{indent}import {renamed}{alias}{comment}{newline}")
                continue
        sourced = re.match(r"from\s+([\w.]+)\s+import\s+", body)
        if sourced and not body.strip().startswith("#"):
            module = sourced.group(1)
            root = module.split(".", 1)[0]
            if root in MODULES:
                renamed = MODULES[root] + module[len(root):]
                line = line.replace(f"from {module} import", f"from {renamed} import", 1)
        lines.append(line)
    return "".join(lines)


def main() -> None:
    originals = {name: (SRC / name).read_text(encoding="utf-8") for name in MOVES}
    for name, dest in MOVES.items():
        target = SRC / dest
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(rewrite(originals[name]), encoding="utf-8")
        shim = (
            f'"""Compatibility shim. Implementation: morpheus.{dest[:-3].replace("/", ".")}."""\n'
            "import runpy\n"
            "import sys\n\n"
            f'if __name__ == "__main__":\n'
            f'    raise SystemExit(runpy.run_module("morpheus.{dest[:-3].replace("/", ".")}", run_name="__main__"))\n'
            "from importlib import import_module\n"
            f"_module = import_module('morpheus.{dest[:-3].replace('/', '.')}')\n"
            "sys.modules[__name__] = _module\n"
        )
        (SRC / name).write_text(shim, encoding="utf-8")
    for package in (
        "morpheus",
        "morpheus/domain",
        "morpheus/planning",
        "morpheus/threat",
        "morpheus/simulation",
        "morpheus/recording",
        "morpheus/model",
        "morpheus/cli",
    ):
        init = SRC / package / "__init__.py"
        if not init.exists():
            init.write_text('"""Morpheus package layer."""\n', encoding="utf-8")


if __name__ == "__main__":
    main()
