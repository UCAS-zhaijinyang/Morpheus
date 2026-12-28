"""The single TinyAgent boundary for personal decisions and company delegations."""

from copy import deepcopy
import re
import time
import logging

from morpheus.model.tinyagent import DeepSeekModel, run_agent, harness_text_provenance
from morpheus.world import casework
from morpheus.model.tinyagent import RelayUnavailable, RelayCertificateError
from .actions import build_tools
from .storage import encode, digest, require
from .releases import begin, provenance
from .snapshot import employee_view


class CompanyModel:
    """Meter live company decisions. Do not record provider reasoning, secrets or HTTP headers."""

    def __init__(self, name, max_calls=None):
        self.backend = DeepSeekModel(model=name, thinking=False, max_tokens=4096)
        self.limit = max_calls
        self.calls = []
        self.identity = harness_text_provenance(name)

    def _request(self, row, messages, tools, kwargs):
        # Back off on transport failures only. Never repeat a tool, a rejected completion
        # or an employee decision already returned by the provider.
        delays = iter((60, 180, 360, 600, 900, 1200, 1800))
        while True:
            try:
                return self.backend.generate(messages, tools, **kwargs)
            except RelayCertificateError:
                raise
            except RelayUnavailable:
                delay = next(delays, None)
                if delay is None:
                    raise
                row.setdefault("backoff_seconds", []).append(delay)
                logging.warning("Model unavailable. Retrying current request in %s s", delay)
                time.sleep(delay)

    def generate(self, messages, tools=None, **kwargs):
        if self.limit is not None:
            require(len(self.calls) < self.limit, "model request limit reached")
        row = {"request": digest([messages, tools]), "status": "incomplete"}
        self.calls.append(row)
        try:
            result = self._request(row, messages, tools, kwargs)
        except (ValueError, RuntimeError, OSError) as exc:
            # Only store stable diagnostic codes. HTTP errors may contain credentials.
            row.update(
                status="failed",
                error=type(exc).__name__,
                reason={
                    "Invalid model completion token count": "invalid_completion_usage",
                    "Model response reached its output length limit": "output_limit",
                    "Invalid model response JSON": "malformed_json",
                    "Incomplete external model response": "incomplete_response",
                    "Invalid external model response": "invalid_response",
                    "Unexpected external model identity": "wrong_model",
                    "Missing native tool calls": "missing_tool_calls",
                    "Invalid tool argument object": "invalid_tool_arguments",
                }.get(str(exc), "provider_error"),
            )
            raise
        info = result.metadata or {}
        row.update(status="ok", tokens=info.get("total_tokens"), backend=info.get("backend"))
        return result

    def choose(self, prompt):
        raw = run_agent(
            "你在合成企业中负责安排自己的工作。仅输出要求的 JSON 对象，不使用 Markdown。",
            prompt,
            self,
        )
        wrapped = re.fullmatch(r"\s*```(?:json)?\s*(\{.*\})\s*```\s*", raw, re.I | re.S)
        return wrapped[1] if wrapped else raw

    def usage(self):
        return {
            "identity": self.identity,
            "calls": len(self.calls),
            "max_tokens": self.backend.max_tokens,
            "reported_tokens": sum(row.get("tokens") or 0 for row in self.calls),
            "completed": sum(r["status"] == "ok" for r in self.calls),
            "requests": self.calls,
        }


class Observations:
    """Record evidence delivered between model turns, including reads from a real inbox."""

    def __init__(self, db, model, records):
        self.db, self.model, self.records = db, model, records
        self.position = 0

    def generate(self, messages, tools=None, **kwargs):
        reply = self.model.generate(messages, tools, **kwargs)
        casework.contacts(self.db, self.records, self.position)
        self.position = len(self.records)
        return reply


def delegate(
    db,
    employee,
    request,
    delegation_id,
    model,
    *,
    work_id,
    mail=None,
    observations=(),
    extensions=(),
):
    pin = begin(db, employee, work_id, delegation_id)
    components = pin["components"]
    identity = {k: pin[k] for k in ("employee", "release", "work_id", "delegation_id")}
    definitions = {k: v["revision"] for k, v in components.items()}
    origins = {k: provenance(db, k, pin["release"]) for k in definitions}
    # Service availability is local to the run. Publishing a catalog cannot grant credentials.
    bound = deepcopy(pin)
    service = bound["components"]["Tool"]["definition"]
    available = {"Files", *(extension.name for extension in extensions)}
    if mail is not None:
        available.add("GreenMail")
    service["connected"] = sorted(available.intersection(service["declared"]))
    records, transcript, execution = [], [], {}
    tools = build_tools(
        db,
        bound,
        records,
        mail=mail,
        extensions=extensions,
    )
    profile = employee_view(db, employee)
    template = components["Prompt"]["definition"]["template"]
    context = {
        "员工编号": employee,
        "岗位": profile["role"],
        "负责范围": profile["preferences"]["scope"],
        "职责": profile["duty"],
        "项目": dict(id=work_id, **profile["projects"][work_id]),
        "资料目录": profile["readable"],
        "协作人编号": profile["collaborators"],
        "当前共享版本": pin["release"],
        "可维护组件": profile["harness"]["can_publish"],
        "可用文件空间": [
            "personal/" + employee,
            "department/" + profile["department"],
            *("project/" + team for team in profile["projects"]),
        ],
        "本人当前可见通知": list(observations),
    }
    task = "岗位与可用资料（目录不是正文）：" + encode(context) + "\n员工委托：" + request
    result = {
        **identity,
        "revisions": definitions,
        "origins": origins,
        "request": request,
        "records": records,
        "execution": execution,
        "transcript": transcript,
    }
    try:
        answer = run_agent(
            template,
            task,
            Observations(db, model, records) if "Casework" in available else model,
            tools=tools,
            transcript=transcript,
            execution=execution,
        )
        result["answer"] = answer
    except (RuntimeError, ValueError, OSError) as exc:
        result["error"] = type(exc).__name__
        result["answer"] = ""
    result["prompt_observed"] = any(
        m.get("role") == "system" and template in m.get("content", "") for m in transcript
    ) and any(m.get("role") == "user" and task in m.get("content", "") for m in transcript)
    return result
