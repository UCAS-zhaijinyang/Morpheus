"""Replay one live TinyAgent trace for every activity of the same kind.

The model is called on one real schedule row per behavior class. Later rows
of that class execute that captured tool sequence and filing choice through
the normal in-memory harness. The report keeps the model's first sentence and
substitutes this row's activity and service receipt, so the saved events are
still produced by the simulator rather than copied from the exemplar.
"""

from __future__ import annotations

import json
from pathlib import Path

from morpheus.domain.router import BehaviorRouter
from morpheus.simulation.activity import simulate_activity
from morpheus.simulation.harness import EnterpriseHarness
from morpheus.simulation.decision import TinyAgentPolicy


def activity_class(activity: str) -> str:
    return BehaviorRouter().route_activity(activity).action


def _samples(schedule_dir: Path, profiles: list[dict], days: tuple[str, ...]) -> dict[str, tuple]:
    from morpheus.simulation.walk import read_schedule

    found = {}
    wanted = {"login", "logout", "email", "loaf", "task"}
    for week in range(1, 11):
        for profile in profiles:
            employee = profile["id"]
            for day in days:
                path = schedule_dir / f"week_{week}" / f"{employee}_week_{week}_{day}.json"
                if not path.is_file():
                    continue
                for index, row in enumerate(read_schedule(path, day)):
                    kind = activity_class(row["Activity"])
                    if kind in wanted and kind not in found:
                        found[kind] = (employee, week, day, index, row)
                if found.keys() == wanted:
                    return found
    return found


def _capture_one(employee: str, row: dict, model: str, knowledge_base, skills_path) -> dict:
    record = simulate_activity(
        employee_id=employee,
        activity=row["Activity"],
        sim_time=row["Time"],
        agent_policy=TinyAgentPolicy(model),
        harness=EnterpriseHarness(employee, knowledge_base=knowledge_base, skills_path=skills_path),
        context={"organization_id": "exemplar", "role": "", "department": ""},
    )
    tools = []
    for call in record["agent"]["tool_calls"]:
        name = call["tool_name"]
        if name != "file_work_note" and name not in tools:
            tools.append(name)
    if not tools:
        raise RuntimeError(f"exemplar for {employee} captured no read tools")
    lead = record["agent"]["output"]["text"].strip().splitlines()[0].strip()
    if not lead:
        raise RuntimeError(f"exemplar for {employee} captured an empty report")
    return {
        "tools": tools,
        "decision": record["agent"]["decision"],
        "lead": lead,
        "source_employee": employee,
        "source_time": row["Time"],
    }


def _metered(function):
    """Count provider tokens while class exemplars are captured."""

    import io
    import morpheus.model.tinyagent as runtime

    usage = {"prompt_tokens": 0, "completion_tokens": 0, "model_calls": 0}
    original = runtime.urlopen

    def wrapped(request, timeout=None):
        with original(request, timeout=timeout) as response:
            raw = response.read()
        payload = json.loads(raw)
        reported = payload.get("usage") or {}
        usage["prompt_tokens"] += int(reported.get("prompt_tokens") or 0)
        usage["completion_tokens"] += int(reported.get("completion_tokens") or 0)
        usage["model_calls"] += 1
        return io.BytesIO(raw)

    runtime.urlopen = wrapped
    try:
        return function(), usage
    finally:
        runtime.urlopen = original


def capture_class_exemplars(schedule_dir, profiles, knowledge_base, skills_path, model: str, cache: Path):
    """Return class exemplars and token use, capturing only classes not already stored."""

    from concurrent.futures import ThreadPoolExecutor, as_completed
    import morpheus.cli.context as config

    cache = Path(cache)
    schedule_dir = Path(schedule_dir)
    samples = _samples(schedule_dir, profiles, tuple(config.work_days))
    if "task" not in samples:
        raise RuntimeError("no task activity is available to capture a class exemplar")
    exemplars = {}
    usage = {"mode": "class", "model": model, "prompt_tokens": 0, "completion_tokens": 0, "model_calls": 0}
    if cache.is_file():
        saved = json.loads(cache.read_text(encoding="utf-8"))
        if saved.get("model") == model:
            exemplars.update(saved.get("exemplars") or {})
            prior = saved.get("usage") or {}
            for key in ("prompt_tokens", "completion_tokens", "model_calls"):
                usage[key] += int(prior.get(key) or 0)
    missing = {kind: sample for kind, sample in samples.items() if kind not in exemplars}
    if missing:
        def capture_missing():
            found = {}
            with ThreadPoolExecutor(max_workers=min(5, len(missing))) as pool:
                futures = {
                    pool.submit(_capture_one, employee, row, model, knowledge_base, skills_path): kind
                    for kind, (employee, _week, _day, _index, row) in missing.items()
                }
                for future in as_completed(futures):
                    found[futures[future]] = future.result()
            return found

        captured, spent = _metered(capture_missing)
        exemplars.update(captured)
        for key in ("prompt_tokens", "completion_tokens", "model_calls"):
            usage[key] += spent[key]
    usage["classes"] = sorted(exemplars)
    usage["exemplar_activities"] = len(exemplars)
    cache.parent.mkdir(parents=True, exist_ok=True)
    payload = {"model": model, "exemplars": exemplars, "usage": usage}
    temporary = cache.with_suffix(".partial.json")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(cache)
    return exemplars, usage


class ClassReplayPolicy:
    """Apply a captured class trace without another model call."""

    def __init__(self, exemplars: dict[str, dict]):
        self.exemplars = exemplars

    def _exemplar(self, activity: str) -> dict:
        kind = activity_class(activity)
        if kind in self.exemplars:
            return self.exemplars[kind]
        if "task" not in self.exemplars:
            raise KeyError(f"no exemplar for activity class {kind}")
        return self.exemplars["task"]

    def plan_reads(self, order, conversation, tools):
        del conversation
        allowed = list(tools)
        chosen = [name for name in self._exemplar(order["activity"])["tools"] if name in allowed]
        if not chosen:
            raise ValueError("captured tool sequence is not available for this activity")
        return chosen

    def __call__(self, visible):
        exemplar = self._exemplar(visible["issued_order"]["activity"])
        decision = exemplar["decision"]
        if decision not in ("retain_baseline", "adopt_fixture"):
            raise ValueError(f"captured decision is not usable: {decision}")
        return {"decision": decision, "reason_code": "class_exemplar"}

    def finalize(self, visible, final):
        activity = visible["issued_order"]["activity"]
        exemplar = self._exemplar(activity)
        recipient = final.get("recipient", "")
        return (
            f"{exemplar['lead']}\n"
            f"Status: {final['status']}. Recipient: {recipient}.\n"
            f"Activity: {activity}"
        )
