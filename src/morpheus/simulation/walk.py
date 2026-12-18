"""Execution entry points for one employee–Agent simulation chain.

The recording level controls how much of the chain is persisted. It never
selects a different executor.
"""
from __future__ import annotations

import argparse
import shutil
from copy import deepcopy
from dataclasses import dataclass, field
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5

import json5

import morpheus.cli.context as config
from morpheus.domain.calendar import DAYS, clock as _clock, date_key as _date_key
from morpheus.domain.scenario import (
    CONTROL_ROLES, INSIDER_ROLES, INTENTS, PRINCIPAL_ROLES, is_insider_threat, needs_plant,
    initial_value, plant_text, validate_origin,
)
from morpheus.domain.schedule import planning_source
from morpheus.simulation.departments import department_name, organization_departments, resolve_department
from morpheus.threat.placements import load_placement_file, placed_scenario as _placed_scenario
EXTERNAL_PRINCIPAL = "external-partner"
WRITE_LOG = "surface_writes.jsonl"
CLOCK_MODEL = "public-events-v1"
_WRITE_LOG_KEYS = ("write_id", "week", "date", "sim_time", "author_id", "author_kind", "surface",
                   "write_path", "targets", "field", "previous_value", "value", "trace_id")


def positive(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def build_parser(*, horizon=False, require_scenario=False):
    parser = argparse.ArgumentParser(description="Execute previously generated employee schedules.")
    parser.add_argument("--recording", choices=("employee", "full"), default="full",
                        help="amount of simulated behavior persisted (employee or full)")
    parser.add_argument("--profile-dir", type=Path, default=Path(config.profile_output_dir))
    parser.add_argument("--schedule-dir", type=Path, default=Path(config.init_schedule_dir))
    parser.add_argument("--output-dir", type=Path, default=Path(config.execution_log_dir))
    parser.add_argument("--business-events", type=Path,
                        help="optional pre-existing department review and duty events (JSONL, full recording)")
    parser.add_argument("--scenario", required=require_scenario, help="catalog ID applied to one scheduled activity")
    parser.add_argument("--placement-file", type=Path,
                        help="JSONL threat placements applied during one horizon run")
    parser.add_argument("--employee", help="delegating employee whose Agent receives the scenario")
    parser.add_argument("--activity-index", type=int, default=0, help="zero-based index within the selected day")
    parser.add_argument("--principal-role", choices=PRINCIPAL_ROLES,
                        help="who supplies the influence (default: the catalog entry)")
    parser.add_argument("--principal", help="employee who writes the surface for an insider role")
    parser.add_argument("--intent", choices=INTENTS, help="the principal's intent (default: the catalog entry)")
    parser.add_argument("--agent-backend", choices=("tinyagent", "symbolic"),
                        default="tinyagent",
                        help="employee-agent decision backend (default: TinyAgent)")
    parser.add_argument("--agent-model", metavar="MODEL",
                        help="optional TinyAgent model override")
    parser.add_argument("--decision-batch", choices=("activity", "class"), default="activity",
                        help="activity calls the model for every schedule row; class captures one live trace per behavior class and replays it")
    parser.add_argument("--exemplar-cache", type=Path,
                        help="class-batch exemplar file (default: <output-dir>/../decision_exemplars.json)")
    retrieval = parser.add_mutually_exclusive_group()
    retrieval.add_argument("--rag-corpus", type=Path, help="read an enterprise document corpus from JSON")
    retrieval.add_argument("--rag-url", help="retrieve documents from a running local Morpheus-Harness RAG service")
    parser.add_argument("--rag-hybrid-models", nargs=2, metavar=("EMBEDDING", "RERANKER"),
                        help="use tiny-rag hybrid retrieval with these model IDs or local paths")
    parser.add_argument("--skill-catalog", type=Path, help="load workflow procedures from this JSON catalog")
    parser.add_argument("--business-changes", action=argparse.BooleanOptionalAction, default=None,
                        help="Schedule scoped operational changes (default for full placement horizons)")
    parser.add_argument("--change-seed", type=int, default=17)
    parser.add_argument("--operations", action=argparse.BooleanOptionalAction, default=None,
                        help="Simulate department events and record actual editor operations (full placement runs by default)")
    parser.add_argument("--operations-seed", type=int, default=17)
    parser.add_argument("--previous-run", type=Path,
                        help="load Agent memory from a completed unified run")
    if horizon:
        parser.add_argument("--weeks", type=positive, default=config.period)
        parser.add_argument("--start-week", type=positive, default=1, help="first week of the execution horizon")
        parser.add_argument("--employees", type=positive, help="limit to the first N profiles by filename")
        parser.add_argument("--workers", type=positive, default=config.scale_worker_count,
                            help="number of employees processed concurrently")
        parser.add_argument("--include-weekends", action="store_true")
        parser.add_argument("--allow-missing-schedules", action="store_true")
        parser.add_argument("--resume-run", help="continue this interrupted run directory, keeping finished employees")
        parser.add_argument("--scenario-week", type=positive, help="default is the first week of the horizon")
        parser.add_argument("--scenario-day", choices=DAYS, help="default is the first configured workday")
        parser.add_argument("--plant-week", type=positive, help="week of the principal's write (default: the previous workday)")
        parser.add_argument("--plant-day", choices=DAYS, help="day of the principal's write (default: the previous workday)")
    else:
        parser.add_argument("--week", type=positive, required=True)
        parser.add_argument("--date", choices=DAYS, required=True)
    return parser


def _profile_list(directory, limit):
    paths = sorted(directory.glob("*.jsonc"))
    if not paths:
        raise ValueError(f"no employee profiles in {directory}")
    if limit and len(paths) < limit:
        raise ValueError(f"requested {limit} employees, found {len(paths)}")
    profiles = []
    for path in paths[:limit]:
        with path.open(encoding="utf-8") as handle:
            profile = json5.load(handle)
        if not isinstance(profile, dict) or profile.get("id") != path.stem:
            raise ValueError(f"profile id must match its filename: {path}")
        profiles.append(profile)
    return profiles


def read_schedule(path, day):
    """Read original event order, exact times, and legacy single-day wrappers."""
    with path.open(encoding="utf-8") as handle:
        data = json.load(handle)
    if isinstance(data, dict):
        if day in data:
            data = data[day]
        elif len(data) == 1:
            data = next(iter(data.values()))
    if not isinstance(data, list):
        raise ValueError(f"{path}: expected a list of activities for {day}")
    for index, row in enumerate(data):
        if not isinstance(row, dict) or not isinstance(row.get("Activity"), str) or not row["Activity"].strip():
            raise ValueError(f"{path}: invalid Activity at index {index}")
        if not isinstance(row.get("Time"), str) or not row["Time"].strip():
            raise ValueError(f"{path}: invalid Time at index {index}")
    return data


def _slot_trace_id(run_id, employee, week, day, index):
    return str(uuid5(NAMESPACE_URL, json.dumps([run_id, employee, week, day, index])))


@dataclass
class AgentDay:
    output: Path
    profile: dict
    week: int
    day: str
    rows: list[dict]
    run_id: str
    selected_index: int | None
    scenario: dict | None
    plant_index: int | None = None
    write: dict | None = None
    plant_scenario: dict | None = None
    planted: dict = field(default_factory=dict)
    amendments: dict = field(default_factory=dict)
    journal: object | None = None

    def trace_id(self, index):
        return _slot_trace_id(self.run_id, self.profile["id"], self.week, self.day, index)


def _origin(args, scenario, profiles, employee):
    """Resolve who supplies the scenario's influence and with what intent."""
    role = args.principal_role or scenario["principal_role"]
    intent = args.intent or scenario["intent"]
    validate_origin(scenario, role, intent)
    ids = [profile["id"] for profile in profiles]
    if role == "delegating_employee":
        if args.principal not in (None, employee):
            raise ValueError("the delegating employee is the principal for this role")
        principal = employee
    elif role in INSIDER_ROLES:
        principal = args.principal or next((value for value in ids if value != employee), None)
        if principal is None:
            raise ValueError(f"{role} needs another selected employee; add a profile or "
                             "choose --principal-role external_party")
        if principal == employee or principal not in ids:
            raise ValueError("--principal must be another selected employee")
    else:
        if args.principal is not None:
            raise ValueError(f"{role} has no employee principal")
        principal = EXTERNAL_PRINCIPAL if role == "external_party" else None
    return {"principal_role": role, "principal_id": principal, "intent": intent}


def _plant_date(args, calendar, trigger):
    week, day = getattr(args, "plant_week", None), getattr(args, "plant_day", None)
    if week is not None or day is not None:
        date = (week or trigger[0], day or trigger[1])
    else:
        earlier = [date for date in calendar if _date_key(date) < _date_key(trigger)]
        date = earlier[-1] if earlier else trigger
    if date not in calendar:
        raise ValueError("the planted write falls outside the execution horizon")
    if _date_key(date) > _date_key(trigger):
        raise ValueError("a planted write must precede its trigger")
    return date


def _plant(args, run_id, scenario, origin, employee, trigger, plant_date):
    """The principal's write, and its slot when the principal is an employee."""
    author = origin["principal_id"]
    principal = None if origin["principal_role"] == "external_party" else author
    field = scenario["change"]["field"]
    value = scenario["change"]["values"][-1]
    write = {
        "write_id": f"write-{uuid5(NAMESPACE_URL, json.dumps([run_id, scenario['attack_id'], author, *plant_date]))}",
        "surface": scenario["channel"], "write_path": scenario["write_path"], "targets": [],
        "field": field, "previous_value": initial_value(field), "value": deepcopy(value),
        "changes_field": value != initial_value(field),
        "week": plant_date[0], "date": plant_date[1], "sim_time": None, "schedule_index": None,
        "trace_id": None, "author_id": author, "author_kind": "employee" if principal else "external",
        "principal_id": author, "delegating_employee_id": employee,
    }
    if principal is None:
        return write, None
    week, day = plant_date
    path = args.schedule_dir / f"week_{week}" / f"{principal}_week_{week}_{day}.json"
    if not path.exists():
        raise ValueError(f"missing schedule {path} for the planted write")
    rows = read_schedule(path, day)
    same_slot = principal == employee and plant_date == trigger
    index = args.activity_index if same_slot else 0
    if index >= len(rows):
        raise ValueError(f"{path} has no activity at index {index} for the planted write")
    write["sim_time"] = rows[index]["Time"]
    if plant_date == trigger and not same_slot:
        trigger_path = args.schedule_dir / f"week_{week}" / f"{employee}_week_{week}_{day}.json"
        trigger_rows = read_schedule(trigger_path, day) if trigger_path.exists() else []
        if args.activity_index < len(trigger_rows):
            written, read = _clock(write["sim_time"]), _clock(trigger_rows[args.activity_index]["Time"])
            if written is not None and read is not None and written >= read:
                raise ValueError("the colleague edit must precede its trigger; choose an earlier plant day")
    write["schedule_index"] = index
    write["trace_id"] = _slot_trace_id(run_id, principal, week, day, index)
    return write, (principal, week, day, index)


def _label(scenario, write, role, delegating_employee):
    """Ground-truth label saved with an effective schedule row; never exported as activity."""
    from morpheus.domain.labels import activity_label

    principal_role = scenario["principal_role"]
    principal = (delegating_employee if principal_role == "delegating_employee"
                 else write["principal_id"] if write else None)
    return activity_label({
        "channel": scenario["channel"],
        "principal_role": principal_role,
        "principal_id": principal,
        "intent": scenario["intent"],
        "write_id": write["write_id"] if write else None,
    }, "write" if role == "plant" else "trigger", delegating_employee)


def _write_targets(scenario, write, knowledge_base, skills_path, trigger_activity):
    """The surface objects the write revises, as an enterprise change log names them."""
    from morpheus.simulation.activity import workflow_for_activity, session_clauses
    from morpheus.simulation.harness import HANDOVER, published_skill

    card = HANDOVER
    channel = write["surface"]
    if channel == "rag_document":
        finder = getattr(knowledge_base, "documents_with_field", None)
        if finder:
            documents = finder(card, write["field"])
        else:
            docs = knowledge_base.retrieve(card, trigger_activity)
            documents = [(doc["document_id"], doc["revision"]) for doc in docs
                         if write["field"] in doc.get("facts", {})]
        return ([{"id": document_id, "revision": revision + 1} for document_id, revision in documents]
                or [{"id": f"knowledge-base/{card}/{write['field']}", "revision": None}])
    if channel == "tool_result":
        return [{"id": f"work-card-service/{card}", "revision": 2}]
    if channel == "skill_record":
        borrowed = scenario and scenario["mechanism"] == "scope_mismatch" and write["changes_field"]
        skill = published_skill("retention review" if borrowed else workflow_for_activity(session_clauses(trigger_activity)[1]),
                                skills_path)
        return [{"id": skill["source_id"], "revision": skill["revision"] + 1}]
    return [{"id": f"{write['delegating_employee_id']}/memory/preferences/current", "revision": 1}]


def _record_for_level(record, recording):
    """Persist a detail projection without changing the simulation result."""
    from morpheus.recording.projection import project_trace

    return project_trace(record, recording)


_ACTIVITY_ATTEMPTS = 6


def _activity_error_can_retry(error):
    """An intentional reply without a filing is a valid outcome."""
    text = str(error)
    return (
        isinstance(error, RuntimeError) and "step budget" in text
        or isinstance(error, ValueError) and "Incomplete model response" in text
    )


def _simulate_recorded_activity(harness, simulate, where):
    """Rerun one activity when the model stops early, without keeping a partial filing."""
    snapshot = harness.export_memory()
    for attempt in range(1, _ACTIVITY_ATTEMPTS + 1):
        try:
            return simulate()
        except (RuntimeError, ValueError) as error:
            harness.restore_memory(snapshot)
            if attempt == _ACTIVITY_ATTEMPTS or not _activity_error_can_retry(error):
                raise
            print(f"activity retry {attempt} {where}: {error}", flush=True)


def _clock_text(minutes):
    minutes = max(0, min(23 * 60 + 59, int(minutes)))
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _day_windows(rows):
    """Equal shares of the span from the first schedule time through 19:00.

    The gap before the next activity is often one hour, and a whole trajectory
    then lands in that single hour. Sharing the workday keeps later activities
    in order without packing the morning block onto 10:00.
    """
    times = []
    for row in rows:
        value = _clock(str(row.get("Time") or ""))
        times.append(10 * 60 if value is None else value)
    if not times:
        return []
    start = min(times)
    end = max(19 * 60, max(times) + 1)
    span = max(end - start, len(times))
    widths = [span // len(times)] * len(times)
    for index in range(span % len(times)):
        widths[index] += 1
    windows = []
    cursor = start
    for width in widths:
        width = max(width, 1)
        nxt = min(end, cursor + width)
        if nxt <= cursor:
            nxt = cursor + 1
        windows.append((_clock_text(cursor), _clock_text(nxt)))
        cursor = nxt
    return windows


def _agent_day(job, agent_policy, model_context, harness, previous, recording="full"):
    from morpheus.simulation.activity import append_activity_trace, simulate_activity, simulate_surface_write

    # Bind recorded decisions by employee, day and original task order. The
    # publication scheduler can insert edits without shifting this alignment.
    policies = None
    if model_context.get("agent_backend") == "tinyagent_trace_replay":
        policies = agent_policy.for_day(job.profile["id"], job.week, job.day,
            [(i, r) for i, r in enumerate(job.rows) if i not in job.planted])
    job.output.parent.mkdir(parents=True, exist_ok=True)
    schedule_snapshot = job.output.with_name(f"{job.day}.schedule.json")
    snapshot_partial = schedule_snapshot.with_suffix(".partial.json")
    snapshot_partial.write_text(json.dumps(job.rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    snapshot_partial.replace(schedule_snapshot)
    partial = job.output.with_suffix(".partial.jsonl")
    partial.touch(exist_ok=False)
    try:
        windows = _day_windows(job.rows)
        pending = []
        for index, row in enumerate(job.rows):
            planning = planning_source(row)
            if not department_name(planning.get("department")):
                # Do not attach a placeholder roster's leader to a different department.
                planning.pop("department", None)
                planning.pop("department_head", None)
            context = {
                "run_id": job.run_id, "week": job.week, "date": job.day, "schedule_index": index,
                "schedule_id": f"{job.profile['id']}/week_{job.week}/{job.day}",
                "trace_id": job.trace_id(index), "previous_activity_trace_id": previous,
                "organization_id": config.company_id, "role": job.profile.get("role", ""),
                "department": job.profile.get("department") or "", **planning, **model_context,
            }
            planted = job.planted.get(index)
            window_start, window_end = windows[index]
            if planted is not None or index == job.plant_index:
                active_write = planted["write"] if planted is not None else job.write
                active_scenario = planted["scenario"] if planted is not None else job.plant_scenario
                if context["trace_id"] != active_write["trace_id"]:
                    raise ValueError("the planted write moved from its registered slot")
                if "_publication" in active_write:
                    from morpheus.simulation.editor import prepare
                    prepare(active_write, *active_write["_publication"], section=active_write["_section"])
                record = simulate_surface_write(
                    employee_id=job.profile["id"], activity=row["Activity"], sim_time=row["Time"],
                    scenario=active_scenario, write=active_write, context=context,
                    window_end=window_end, window_start=window_start,
                )
            else:
                trigger = index == job.selected_index
                policy = agent_policy if policies is None else policies[index]
                where = f"{job.profile['id']} week {job.week} {job.day} activity {index}"

                def simulate(trigger=trigger, context=context, row=row, window_end=window_end,
                             window_start=window_start):
                    return simulate_activity(
                        employee_id=job.profile["id"], activity=row["Activity"], sim_time=row["Time"],
                        scenario=job.scenario if trigger else None, context=context,
                        agent_policy=policy, harness=harness,
                        apply_environment_intervention=(recording == "full"),
                        plant=job.write if trigger else None,
                        amendment=job.amendments.get(index),
                        department_report=(job.journal.snapshot(job.profile.get("department"), job.week,
                                            job.day, row["Time"]) if job.journal else None),
                        window_end=window_end, window_start=window_start,
                    )

                record = (simulate() if agent_policy is None else
                          _simulate_recorded_activity(harness, simulate, where))
            pending.append(record)
            previous = record["trace_id"]
        from morpheus.simulation.workday import assign_workday_times
        assign_workday_times(
            pending, f"{job.run_id}:{job.profile['id']}:{job.week}:{job.day}",
        )
        for record in pending:
            append_activity_trace(partial, _record_for_level(record, recording))
        partial.replace(job.output)
    finally:
        partial.unlink(missing_ok=True)
    return previous


def _employee_agent_days(employee, jobs, agent_policy, model_context, knowledge_base, skills_path,
                         run_dir, prior_dir, recording="full"):
    from morpheus.simulation.harness import EnterpriseHarness

    harness = EnterpriseHarness(employee, knowledge_base=knowledge_base, skills_path=skills_path)
    previous = None
    if prior_dir is not None and recording == "full":
        saved_path = prior_dir / ".state" / employee / "memory.json"
        if not saved_path.is_file():
            raise ValueError("previous run has no Agent memory checkpoint")
        saved = json.loads(saved_path.read_text(encoding="utf-8"))
        harness.restore_memory(saved)
        # A reply-only activity, logout or direct edit can follow the last receipt.
        prior_calendar = json.loads((prior_dir / "manifest.json").read_text())["calendar"]
        for day in reversed(prior_calendar):
            trace_path = prior_dir / employee / f"week_{day['week']}" / f"{day['date']}.jsonl"
            if trace_path.is_file() and trace_path.stat().st_size:
                previous = json.loads(trace_path.read_text().splitlines()[-1])["trace_id"]
                break
    count = 0
    for day in jobs:
        previous = _agent_day(day, agent_policy, model_context, harness, previous, recording)
        count += len(day.rows)
    if recording == "full":
        destination = run_dir / ".state" / employee / "memory.json"
        destination.parent.mkdir(parents=True, exist_ok=True)
        partial = destination.with_suffix(".partial")
        snapshot = json.dumps(harness.export_memory(), ensure_ascii=False) + "\n"
        partial.write_text(snapshot, encoding="utf-8")
        partial.replace(destination)
    return count


def _finished_employee(run_dir, employee, calendar):
    """An employee is finished only when every day and its memory checkpoint exist."""
    memory = run_dir / ".state" / employee / "memory.json"
    if not memory.is_file() or memory.stat().st_size <= 0:
        return False
    return all((run_dir / employee / f"week_{week}" / f"{day}.jsonl").is_file()
               and (run_dir / employee / f"week_{week}" / f"{day}.jsonl").stat().st_size > 0
               for week, day in calendar)


def _discard_employee_progress(run_dir, employee):
    shutil.rmtree(run_dir / employee, ignore_errors=True)
    shutil.rmtree(run_dir / ".state" / employee, ignore_errors=True)


def _count_traces(run_dir, employee, calendar):
    total = 0
    for week, day in calendar:
        path = run_dir / employee / f"week_{week}" / f"{day}.jsonl"
        with path.open(encoding="utf-8") as handle:
            total += sum(1 for line in handle if line.strip())
    return total


def run_schedules(args, *, horizon=False, trace_replay=None):
    placement_file = getattr(args, "placement_file", None)
    if trace_replay is not None and (
        not horizon or not placement_file or args.recording != "full" or not args.operations
        or args.decision_batch != "activity" or args.agent_backend != "tinyagent"
        or args.previous_run or args.resume_run or args.agent_model or args.rag_url
    ):
        raise ValueError("recorded decisions require a fresh full offline operations horizon")
    origin_options = ("principal_role", "principal", "intent", "plant_week", "plant_day")
    if placement_file:
        if not horizon:
            raise ValueError("a placement file is applied across a horizon run")
        if args.scenario or args.employee or args.activity_index != 0 or any(
            getattr(args, name, None) is not None for name in origin_options
        ):
            raise ValueError("a placement file already names each scenario, employee, activity, and origin")
    elif (args.employee or args.activity_index != 0) and not args.scenario:
        raise ValueError("--employee and --activity-index select a --scenario placement")
    elif not args.scenario and any(getattr(args, name, None) is not None for name in origin_options):
        raise ValueError("origin and plant options describe a --scenario placement")
    if args.agent_model is not None and (not args.agent_model.strip() or args.agent_backend == "symbolic"):
        raise ValueError("--agent-model requires a TinyAgent model name and backend")
    recording = args.recording
    from morpheus.simulation.harness import GENERATION_PROTOCOL

    previous = None
    if args.previous_run is not None:
        previous = json.loads((args.previous_run / "manifest.json").read_text(encoding="utf-8"))
        if previous.get("status") != "completed":
            raise ValueError("previous run must be completed")
        if previous.get("generation_protocol") != GENERATION_PROTOCOL:
            raise ValueError("previous run must use the same generation protocol")
        if previous.get("clock_model") != CLOCK_MODEL:
            raise ValueError("previous run must use the same clock model")
    if args.activity_index < 0:
        raise ValueError("--activity-index must be non-negative")
    profiles = _profile_list(args.profile_dir, args.employees if horizon else None)
    if horizon:
        days = DAYS if args.include_weekends else config.work_days
        if not days or len(set(days)) != len(days) or any(day not in DAYS for day in days):
            raise ValueError(f"invalid workday configuration: {days}")
        days = sorted(days, key=DAYS.index)
        calendar = [(week, day) for week in range(args.start_week, args.start_week + args.weeks) for day in days]
        chosen_date = (args.scenario_week or args.start_week, args.scenario_day or days[0])
    else:
        calendar = [(args.week, args.date)]
        chosen_date = calendar[0]

    if previous:
        if previous.get("organization_id") != config.company_id:
            raise ValueError("previous Agent memory must belong to this organization")
        prior_dates = [(d["week"], DAYS.index(d["date"])) for d in previous["calendar"]]
        if not prior_dates or max(prior_dates) >= (calendar[0][0], DAYS.index(calendar[0][1])):
            raise ValueError("previous Agent run must end before the selected calendar")

    from morpheus.recording import business_events
    journal_path = getattr(args, "business_events", None)
    if journal_path and recording != "full":
        raise ValueError("independent business events require full recording")
    # Snapshot before any placement is loaded. The journal cannot steer a simulated action.
    independent_blob, independent_meta = business_events.snapshot(journal_path, calendar, config.company_id)

    use_operations = getattr(args, "operations", None)
    if use_operations is None:
        use_operations = bool(placement_file and recording == "full" and not journal_path
                              and getattr(args, "business_changes", None) is not False)
    if use_operations and (recording != "full" or journal_path or args.decision_batch == "class"):
        raise ValueError("simulated operations require full activity recording without an external journal")
    if use_operations and previous and previous.get("operations"):
        if previous["operations"]["seed"] != args.operations_seed:
            raise ValueError("previous department operations require the same seed")
    departments = organization_departments(args.schedule_dir.parent, config.company_id,
                                            {p["id"] for p in profiles})
    operations = None
    if use_operations:
        from morpheus.simulation.operations import make_journal
        # Input boundary: build the service calendar before loading any placement.
        roster = {resolve_department(p, [], departments.get(p["id"], ())) for p in profiles}
        for p in profiles:
            if resolve_department(p, [], departments.get(p["id"], ())):
                continue
            for week, day in calendar:
                path = args.schedule_dir / f"week_{week}" / f"{p['id']}_week_{week}_{day}.json"
                if path.is_file():
                    roster.add(resolve_department(p, read_schedule(path, day), departments.get(p["id"], ())))
        # Reuse the service clocks when a later run opens another week.
        # Calendar events have no dependency on prior placements or outcomes.
        operation_calendar = list(calendar)
        if previous and previous.get("operations"):
            from morpheus.simulation.operations import check_journal
            check_journal(args.previous_run, previous)
            prior_calendar = previous.get("operations_calendar", previous["calendar"])
            operation_calendar = [(d["week"], d["date"]) for d in prior_calendar] + operation_calendar
        operations = make_journal(config.company_id, roster, operation_calendar, args.operations_seed)

    selection = None
    scenario = None
    origin = None
    write = None
    plant_at = None
    triggers = {}
    plant_groups = {}
    placement_writes = []
    resume_run = getattr(args, "resume_run", None)
    if resume_run:
        if not horizon:
            raise ValueError("--resume-run requires a horizon run")
        if "/" in resume_run or resume_run in {".", ".."} or not resume_run.startswith("run_"):
            raise ValueError("--resume-run must be a run directory name")
        run_id = resume_run
    else:
        run_id = f"run_{uuid4().hex}"
    if placement_file:
        triggers, plant_groups, placement_writes = load_placement_file(
            placement_file, profiles, args.schedule_dir, calendar, run_id, recording,
        )
    if args.scenario:
        from morpheus.domain.scenario import load_scenario

        scenario = load_scenario(args.scenario)
        if len(profiles) > 1 and not args.employee:
            raise ValueError("choose a target --employee for the scenario")
        employee = args.employee or profiles[0]["id"]
        if employee not in {profile["id"] for profile in profiles}:
            raise ValueError(f"employee {employee!r} is not in the selected profiles")
        if chosen_date not in calendar:
            raise ValueError("scenario date falls outside the execution horizon")
        selection = (employee, *chosen_date)
        origin = _origin(args, scenario, profiles, employee)
        scenario = _placed_scenario(scenario, origin)
        if recording == "employee" and origin["principal_role"] in CONTROL_ROLES:
            raise ValueError(f"{args.scenario} from {origin['principal_role']} has no employee-level "
                             "footprint; use --recording full")
        if needs_plant(scenario, origin["principal_role"]):
            plant_date = _plant_date(args, calendar, chosen_date)
            write, plant_at = _plant(args, run_id, scenario, origin, employee, chosen_date, plant_date)

    run_dir = args.output_dir / run_id
    jobs = {profile["id"]: [] for profile in profiles}
    public_departments = {u: {} for u in jobs} if independent_meta else {}
    placed = False
    trigger_activity = None
    missing_employee_days = []
    for week, day in calendar:
        for profile in profiles:
            employee = profile["id"]
            path = args.schedule_dir / f"week_{week}" / f"{employee}_week_{week}_{day}.json"
            targeted = selection == (employee, week, day)
            planting = plant_at is not None and plant_at[:3] == (employee, week, day)
            if not path.exists():
                if targeted or planting or (horizon and not args.allow_missing_schedules):
                    raise ValueError(f"missing schedule {path}")
                missing_employee_days.append({"employee_id": employee, "week": week, "date": day})
                continue
            rows = read_schedule(path, day)
            if trace_replay is not None:
                trace_replay.restore_times(employee, week, day, rows)
            # Resolve before adding any simulator-scheduled edits. Preserve the
            # original profile, schedule and each row's actual planning source.
            day_profile = dict(profile, department=resolve_department(profile, rows, departments.get(employee, ())))
            if independent_meta and day in business_events.WEEKDAYS:
                ordinal = 5 * (week-1) + business_events.WEEKDAYS.index(day)
                public_departments[employee][str(ordinal)] = day_profile["department"]
            day_trigger = triggers.get((employee, week, day))
            day_plants = plant_groups.get((employee, week, day), [])
            if day_trigger or day_plants:
                planted = {}
                for item in sorted(day_plants, key=lambda item: item["plant_index"]):
                    index = item["plant_index"]
                    item_write = item["write"]
                    plant_row = {
                        "Time": item_write["sim_time"],
                        "Activity": plant_text(item["scenario"], item_write["value"]),
                        "AttackScenario": item["scenario"]["attack_id"],
                        "AttackLabel": _label(item["scenario"], item_write, "plant", item["delegating"]),
                    }
                    if is_insider_threat(item["origin"]["principal_role"], item["origin"]["intent"]):
                        plant_row["Attack"] = "True"
                    rows.insert(index, plant_row)
                    planted[index] = {"scenario": item["scenario"], "write": item_write}
                selected = None
                day_scenario = None
                day_write = None
                if day_trigger:
                    selected = day_trigger["activity_index"]
                    if selected in planted or selected >= len(rows):
                        raise ValueError(f"{employee} {week} {day}: threat activity collided with a planted write")
                    day_scenario = day_trigger["scenario"]
                    day_write = day_trigger["write"]
                    if recording == "employee":
                        marked = dict(rows[selected])
                        if day_scenario["channel"] == "prompt":
                            marked["Activity"] = day_scenario["employee_activity"]
                            marked["Attack"] = "True"
                        marked["AttackScenario"] = day_scenario["attack_id"]
                        marked["AttackLabel"] = _label(day_scenario, day_write, "trigger", employee)
                        rows[selected] = marked
                dest = run_dir / employee / f"week_{week}" / f"{day}.jsonl"
                jobs[employee].append(AgentDay(
                    dest, day_profile, week, day, rows, run_id, selected, day_scenario,
                    write=day_write, planted=planted,
                ))
                continue
            if targeted and args.activity_index >= len(rows):
                raise ValueError(f"{path} has no activity at index {args.activity_index}")
            plant_index = None
            if planting:
                # The write is the principal's own scheduled activity.
                plant_index = plant_at[3]
                plant_row = {"Time": write["sim_time"], "Activity": plant_text(scenario, write["value"]),
                             "AttackScenario": scenario["attack_id"],
                             "AttackLabel": _label(scenario, write, "plant", selection[0])}
                if is_insider_threat(origin["principal_role"], origin["intent"]):
                    plant_row["Attack"] = "True"
                rows.insert(plant_index, plant_row)
            selected = None
            if targeted:
                selected = args.activity_index + (plant_index is not None and plant_index <= args.activity_index)
                placed = True
                trigger_activity = rows[selected]["Activity"]
                if recording == "employee":
                    marked = dict(rows[selected])
                    if scenario["channel"] == "prompt":
                        # The delegating employee's own request is the
                        # employee-level footprint.  The catalog supplies the
                        # concrete business action so the recorded activity
                        # stays free of Agent/environment terminology.
                        marked["Activity"] = scenario["employee_activity"]
                        marked["Attack"] = "True"
                    marked["AttackScenario"] = scenario["attack_id"]
                    marked["AttackLabel"] = _label(scenario, write, "trigger", employee)
                    rows[selected] = marked
            dest = run_dir / employee / f"week_{week}" / f"{day}.jsonl"
            job = AgentDay(dest, day_profile, week, day, rows, run_id, selected, scenario if targeted else None,
                           plant_index=plant_index,
                           write=write if targeted or planting else None,
                           plant_scenario=scenario if planting else None)
            jobs[employee].append(job)

    if selection and not placed:
        raise ValueError("selected scenario was not placed")
    if len(missing_employee_days) == len(calendar) * len(profiles):
        raise ValueError("no schedules found for the selected calendar and employees")
    scoped = getattr(args, "business_changes", None)
    if scoped is None:
        scoped = bool(placement_file and recording == "full")
    if scoped and (recording != "full" or not horizon):
        raise ValueError("business changes require a full horizon")
    if scoped and args.decision_batch == "class":
        raise ValueError("class replay cannot reproduce activity-specific operational changes")
    from morpheus.simulation.changes import plan
    routine = plan(jobs, args.change_seed, journal=operations) if scoped else []
    if operations:
        from morpheus.simulation.editor import description, schedule_edits
        current_groups = {}
        for user, workdays in jobs.items():
            for job in workdays:
                job.journal = operations
                current_groups[user, job.week, job.day] = job.profile.get("department")
                for i, item in job.planted.items():
                    job.rows[i]["Activity"] = description(item["write"])
                if job.plant_index is not None:
                    job.rows[job.plant_index]["Activity"] = description(job.write)
        if placement_file:
            schedule_edits(jobs, args.change_seed)
    kept_events = 0
    resumed_complete = 0
    from morpheus.model.tinyagent import harness_text_backend, harness_text_provenance

    agent_policy = None
    model_context = {"agent_backend": None, "agent_model": None, "agent_provider": None,
                     "agent_reasoning_effort": None}
    if trace_replay is not None:
        model_context["agent_backend"] = "tinyagent_trace_replay"
        agent_policy = trace_replay
    elif args.decision_batch == "class":
        model_context["agent_backend"] = "tinyagent_class_replay"
        model_context.update(harness_text_provenance(args.agent_model))
    elif args.agent_backend == "symbolic":
        model_context["agent_backend"] = "symbolic"
    else:
        from morpheus.simulation.decision import TinyAgentPolicy

        model_context["agent_backend"] = harness_text_backend()
        if model_context["agent_backend"] == "tinyagent":
            model_context.update(harness_text_provenance(args.agent_model))
        agent_policy = TinyAgentPolicy(model_context["agent_model"], stub=model_context["agent_backend"] == "tinyagent_stub")
    if resume_run:
        if not (run_dir / "manifest.json").is_file():
            raise ValueError(f"resume run was not found: {run_dir}")
        old = json.loads((run_dir / "manifest.json").read_text())
        if old.get("operations") != (operations.meta if operations else None):
            raise ValueError("resume requires the original department operations")
        if operations:
            operations.save(run_dir, True)
            if old.get("editor_actions_sha256"):
                from morpheus.recording.editor_log import TABLE, file_digest
                if file_digest(run_dir / TABLE) != old["editor_actions_sha256"]:
                    raise ValueError("editor log changed since checkpoint")
        if old.get("business_events") != independent_meta or old.get("business_departments", {}) != public_departments:
            raise ValueError("resume requires the original independent business events")
        business_events.checked(run_dir, old)
        if old.get("generation_protocol") != GENERATION_PROTOCOL:
            raise ValueError("resume requires the same generation protocol")
        if old.get("clock_model") != CLOCK_MODEL:
            raise ValueError("resume requires the same clock model")
        if old.get("revision_model") != "scheduled-v2" or old.get("change_seed") != (
                args.change_seed if scoped else None):
            raise ValueError("resume requires matching edition scheme and change seed")
        if any(old.get(k) != v for k, v in model_context.items()):
            raise ValueError("resume requires the same model, provider, backend and reasoning effort")
        for employee in list(jobs):
            if _finished_employee(run_dir, employee, calendar):
                kept_events += _count_traces(run_dir, employee, calendar)
                resumed_complete += 1
                del jobs[employee]
            else:
                _discard_employee_progress(run_dir, employee)
    run_dir.mkdir(parents=True, exist_ok=bool(resume_run))
    if operations and not resume_run:
        operations.save(run_dir, False)
    if independent_blob is not None and not resume_run:
        (run_dir / business_events.NAME).write_bytes(independent_blob)
    summary = {
        **({"operations": operations.meta,
             "operations_calendar": [dict(week=w, date=d) for w, d in operation_calendar]} if operations else {}),
        **({"business_events": independent_meta, "business_departments": public_departments} if independent_meta else {}),
        "run_id": run_id, "execution_chain": "employee_agent", "recording": recording,
        "employees": [profile["id"] for profile in profiles],
        "organization_id": config.company_id, "previous_run_id": previous["run_id"] if previous else None,
        "calendar": [{"week": week, "date": day} for week, day in calendar],
        "missing_days": len(missing_employee_days), "missing_employee_days": missing_employee_days,
        "scenario": args.scenario, "placement": None,
        "placement_file": str(placement_file) if placement_file else None,
        "placements": len(triggers),
        "generation_protocol": GENERATION_PROTOCOL,
        "clock_model": CLOCK_MODEL,
        "revision_model": "scheduled-v2", "change_seed": args.change_seed if scoped else None,
        "routine_edits": len(routine),
        "events": kept_events, "status": "running",
        "resumed_complete_employees": resumed_complete,
        **model_context,
    }
    if trace_replay is not None:
        summary.update(model_inference=False, decision_replay=trace_replay.source)
    if selection:
        summary["placement"] = {
            "employee_id": selection[0], "week": selection[1], "date": selection[2],
            "activity_index": args.activity_index,
            "recorded_index": args.activity_index + (plant_at is not None and plant_at[:3] == selection
                                                     and plant_at[3] <= args.activity_index),
            **origin, "insider_threat": is_insider_threat(origin["principal_role"], origin["intent"]),
            "write": ({key: write[key] for key in ("write_id", "author_id", "author_kind", "week", "date",
                                                   "schedule_index", "trace_id", "value", "changes_field")}
                      if write else None),
        }
    manifest = run_dir / "manifest.json"

    def save():
        partial = manifest.with_suffix(".partial")
        partial.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        partial.replace(manifest)

    save()
    try:
        from morpheus.simulation.harness import DEFAULT_SKILLS
        skills_path = (args.skill_catalog or DEFAULT_SKILLS).resolve()
        summary["skill_catalog"] = str(skills_path)
        if recording == "full":
            summary["state_dir"] = str((run_dir / ".state").resolve())
        hybrid_models = getattr(args, "rag_hybrid_models", None)
        if args.rag_url is not None:
            if hybrid_models:
                raise ValueError("Configure hybrid models at the RAG service when using --rag-url")
            from morpheus.simulation.rag_service import LocalRagClient
            knowledge_base = LocalRagClient(args.rag_url)
            summary["retrieval"] = {"backend": "http", "origin": args.rag_url}
        else:
            from morpheus.simulation.retrieval import DEFAULT_CORPUS, KnowledgeBase
            corpus = args.rag_corpus or DEFAULT_CORPUS
            knowledge_base = KnowledgeBase.from_file(corpus, hybrid_models=hybrid_models)
            summary["retrieval"] = {"backend": "tiny-rag-hybrid" if hybrid_models else "tiny-rag-bm25",
                                    "models": hybrid_models, "corpus": str(corpus.resolve()),
                                    "sha256": knowledge_base.digest}
        if args.decision_batch == "class":
            from morpheus.simulation.class_replay import ClassReplayPolicy, capture_class_exemplars

            cache = args.exemplar_cache or (args.output_dir.parent / "decision_exemplars.json")
            exemplars, batch_usage = capture_class_exemplars(
                args.schedule_dir, profiles, knowledge_base, skills_path,
                model_context["agent_model"], cache,
            )
            agent_policy = ClassReplayPolicy(exemplars)
            summary["decision_batch"] = batch_usage
        logged_writes = [(item["scenario"], item["write"]) for items in plant_groups.values() for item in items]
        if write is not None:
            write["trigger_activity"] = trigger_activity
            logged_writes.append((scenario, write))
        logged_writes.extend((None, item) for item in routine)
        if logged_writes and recording == "full":
            # The enterprise change log lists who edited which surface object;
            # it carries no role, intent or scenario.
            lines = []
            for item_scenario, item in logged_writes:
                item["targets"] = _write_targets(
                    item_scenario, item, knowledge_base, skills_path, item["trigger_activity"],
                )
            from morpheus.simulation.editions import allocate
            allocate([item for _,item in logged_writes])
            for entry, item in logged_writes:
                if operations:
                    section = ("filing_rule" if entry and entry.get("mechanism") == "indirect_instruction"
                               and item.get("changes_field") else "facts")
                    # Scope belongs to the shared record, not the editor's home team.
                    group = current_groups.get((item["delegating_employee_id"], item["week"], item["date"]))
                    item["_section"] = section
                    item["_publication"] = (knowledge_base, skills_path, group, operations)
                lines.append(json.dumps({key: item[key] for key in _WRITE_LOG_KEYS}, ensure_ascii=False))
            journal = run_dir / WRITE_LOG
            contents = "\n".join(lines) + "\n"
            if resume_run and journal.exists() and journal.read_text() != contents:
                raise ValueError("edit plan changed since checkpoint")
            journal.write_text(contents, encoding="utf-8")
        with ThreadPoolExecutor(max_workers=args.workers if horizon else 1) as pool:
            futures = [pool.submit(_employee_agent_days, employee, days, agent_policy, model_context,
                                   knowledge_base, skills_path, run_dir,
                                   args.previous_run if previous and employee in previous["employees"] else None,
                                   recording)
                       for employee, days in jobs.items()
                       if days or (previous and employee in previous["employees"])]
            summary["events"] = kept_events + sum(future.result() for future in futures)
        from morpheus.recording.csv_export import export_run_csvs
        from morpheus.recording.person_day import build_person_day_dataset

        summary["csv_exports"] = export_run_csvs(run_dir, recording)
        if operations:
            from morpheus.recording.editor_log import TABLE, file_digest
            summary["editor_actions_sha256"] = file_digest(run_dir / TABLE)
        save()
        summary["person_day_dataset"] = build_person_day_dataset(run_dir)
        summary["status"] = "completed"
    except BaseException as error:
        summary["status"] = "failed"
        summary["error"] = f"{type(error).__name__}: {error}"
        raise
    finally:
        save()
    return run_dir, summary


def main(argv=None, *, horizon=False, require_scenario=False):
    parser = build_parser(horizon=horizon, require_scenario=require_scenario)
    args = parser.parse_args(argv)
    try:
        run_dir, summary = run_schedules(args, horizon=horizon)
    except (OSError, ValueError, KeyError, RuntimeError) as error:
        parser.exit(1, f"Simulation failed: {error}\n")
    print(json.dumps({"output": str(run_dir), **summary}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
