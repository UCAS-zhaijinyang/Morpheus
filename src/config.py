# ========= Copyright (c) 2026 TTFISH. Licensed under the MIT License. =========
# See the LICENSE file in the project root for the full license text.
#
# SPDX-License-Identifier: MIT
# ==============================================================================
# system config

import os
from pathlib import Path

from dotenv import load_dotenv


load_dotenv()

repository_root = Path(__file__).resolve().parent.parent
base_dir = os.environ.get("MORPHEUS_BASE_DIR", str(repository_root))  ###### 1 #######
env_path = f"{base_dir}/.env"

# scenario name
run_name = os.environ.get("MORPHEUS_RUN_NAME", "harness_run")

# company_id = "tech_company" ###### 2 #######
# company_id = "finance_corporation"
company_id = os.environ.get("MORPHEUS_COMPANY_ID", "medical_institution")

# company_type = "Game Company"
# company_type = "Finance Corporation (Quantitative Hedge Fund)" #
company_type = os.environ.get(
    "MORPHEUS_COMPANY_TYPE",
    "Medical Institution (Small Community Hospital)",
)  ###### 3 #######

# profile output directory
profile_output_dir = f"{base_dir}/{run_name}/generated_members"
# Agent identity and authority registry
agent_registry_path = os.environ.get(
    "MORPHEUS_AGENT_REGISTRY",
    f"{base_dir}/{run_name}/agent_registry.json",
)

company_config_path = f"{base_dir}/{run_name}/team/{company_id}.json"

# meeting log directory
meeting_log_dir = f"{base_dir}/{run_name}/meeting_logs"
# initial schedule directory
init_schedule_dir = f"{base_dir}/{run_name}/init_schedule"
# execution log directory
execution_log_dir = f"{base_dir}/{run_name}/execution_logs"

# goal of the company
# goal = "The goal of your company is to construct a Third-person shooter game from the beginning." ####### 4 #######
# goal = "The goal of your company is to design and register a market-neutral statistical arbitrage fund targeting UHNWIs (Ultra-High-Net-Worth Individuals) under SEC regulations from the beginning."
goal = os.environ.get(
    "MORPHEUS_GOAL",
    "The goal of your institution (small community hospital) is to complete electronic health record collection and seasonal influenza trend analysis from the beginning.",
)

period = int(os.environ.get("MORPHEUS_PERIOD_WEEKS", "1"))
employee_number = int(os.environ.get("MORPHEUS_EMPLOYEE_NUMBER", "5"))
daily_schedule_target_entries = max(
    1,
    int(os.environ.get("MORPHEUS_DAILY_SCHEDULE_TARGET", "3")),
)
daily_schedule_max_entries = max(
    daily_schedule_target_entries,
    int(os.environ.get("MORPHEUS_DAILY_SCHEDULE_MAX", "4")),
)

# date for starters
base_date = "2026-11-12"
# maximum number of attempts for query LLM for structured output
max_attempt = 5
# maximum query loop
round_limit = 5

# loaf parameters
loaf_rate = 0.3
loaf_interval = 40

# time simulation
sim_seconds = 15
interval_seconds = 5
workday_start = os.environ.get("MORPHEUS_WORKDAY_START", "10:00")
workday_end = os.environ.get("MORPHEUS_WORKDAY_END", "19:00")
work_days = tuple(
    day.strip()
    for day in os.environ.get(
        "MORPHEUS_WORK_DAYS",
        "Monday,Tuesday,Wednesday,Thursday,Friday",
    ).split(",")
    if day.strip()
)

# Number of employee–Agent schedule files handled concurrently in horizon runs.
scale_worker_count = int(os.environ.get("MORPHEUS_SCALE_WORKERS", "8"))
harness_stub_mode = False
