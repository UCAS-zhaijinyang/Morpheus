"""The single TinyAgent boundary for personal decisions and company delegations."""

from copy import deepcopy
from functools import partial
from threading import Lock
from types import SimpleNamespace
import re
import time
import logging

from morpheus.model.tinyagent import DeepSeekModel, run_agent, harness_text_provenance
from morpheus.world.provenance import contacts
from .workspace import spaces
from morpheus.model.tinyagent import RelayUnavailable, RelayCertificateError
from .actions import build_tools, connected_services
from .metrics import model_request_id, transport_usage
from .storage import encode, digest, require
from .releases import begin, provenance
from .snapshot import _meta, employee_view


class CompanyModel:
    """Meter live company decisions. Do not record provider reasoning, secrets or HTTP headers."""

    def __init__(self, name, max_calls=None):
        self.backend = DeepSeekModel(model=name, thinking=False, max_tokens=4096)
        self.limit = max_calls
        self.calls = []
        self._lock = Lock()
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
        row = {"request": digest([messages, tools]), "status": "incomplete"}
        if fmt := kwargs.get("response_format"):
            row["format"] = fmt["json_schema"]["name"]
            row["request"] = digest([messages, tools, fmt])
        request_id = model_request_id.get()
        if request_id is not None:
            require(type(request_id) is int and request_id > 0, "invalid model request ID")
            row["request_id"] = request_id
        # Publish one placeholder, then replace it atomically. No lock spans a wire call.
        with self._lock:
            index = len(self.calls)
            if self.limit is not None:
                require(index < self.limit, "model request limit reached")
            self.calls.append(row.copy())
        row.update(
            transport_attempts=0,
            stream_attempts=0,
            transport_seconds=0.0,
            transport_backoff_seconds=0,
            transport_failures={},
        )
        started = time.monotonic()
        token = transport_usage.set(row)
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
        else:
            info = result.metadata or {}
            row.update(status="ok", tokens=info.get("total_tokens"), backend=info.get("backend"))
            return result
        finally:
            transport_usage.reset(token)
            row["elapsed_seconds"] = round(time.monotonic() - started, 6)
            row["transport_seconds"] = round(row["transport_seconds"], 6)
            with self._lock:
                self.calls[index] = row

    def choose(self, prompt, *, response_format=None):
        model = self
        if response_format is not None:
            # A local wrapper keeps the shared model stateless across concurrent employees.
            model = SimpleNamespace(
                generate=partial(self.generate, response_format=response_format)
            )
        raw = run_agent(
            "你在合成企业中负责安排自己的工作。仅输出要求的 JSON 对象，不使用 Markdown。",
            prompt,
            model,
        )
        wrapped = re.fullmatch(r"\s*```(?:json)?\s*(\{.*\})\s*```\s*", raw, re.I | re.S)
        return wrapped[1] if wrapped else raw

    def usage(self):
        with self._lock:
            rows = deepcopy(self.calls)
        rows.sort(key=lambda row: row.get("request_id", 0))
        return {
            "identity": self.identity.copy(),
            "calls": len(rows),
            "max_tokens": self.backend.max_tokens,
            "reported_tokens": sum(row.get("tokens") or 0 for row in rows),
            "completed": sum(r["status"] == "ok" for r in rows),
            "failed": sum(r["status"] == "failed" for r in rows),
            "requests": rows,
        }


class Observations:
    """Record evidence delivered between model turns, including reads from a real inbox."""

    def __init__(self, db, model, records, incoming=None):
        self.incoming = incoming
        self.db, self.model, self.records = db, model, records
        self.position = 0

    def generate(self, messages, tools=None, **kwargs):
        if self.incoming and (updates := self.incoming()):
            # A fresh view of pending changes, only on existing model turns.
            # Do not copy it into the employee's persistent conversation.
            messages = [
                *messages,
                dict(role="user", content="委托期间新增的未读通知（仅元数据）" + encode(updates)),
            ]
        reply = self.model.generate(messages, tools, **kwargs)
        contacts(self.db, self.records, self.position)
        self.position = len(self.records)
        return reply


def start_job(db, employee, work_id, delegation_id, request):
    """Both free-form delegations and signed minutes use the employee's pinned tools."""
    pin = begin(db, employee, work_id, delegation_id)
    identity = {k: pin[k] for k in ("employee", "release", "work_id", "delegation_id")}
    revisions = {k: v["revision"] for k, v in pin["components"].items()}
    origins = {k: provenance(db, k, pin["release"]) for k in revisions}
    return pin, dict(**identity, revisions=revisions, origins=origins, request=request, records=[])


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
    on_action=None,
    incoming=None,
):
    pin, result = start_job(db, employee, work_id, delegation_id, request)
    components = pin["components"]
    # Service availability is local to the run. Publishing a catalog cannot grant credentials.
    service = connected_services(components["Tool"]["definition"], extensions, mail)
    components["Tool"]["definition"] = service
    records, transcript, execution = result["records"], [], {}
    result.update(execution=execution, transcript=transcript)
    tools = build_tools(
        db,
        pin,
        records,
        mail=mail,
        extensions=extensions,
        on_action=(lambda start: on_action(result, start)) if on_action else None,
    )
    profile = employee_view(db, employee, services=service)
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
        "可用文件空间": spaces(db, employee) if "Workspace" in service["connected"] else [],
        "本人当前可见通知": list(observations),
    }
    if "feedback" in profile["harness"]:
        context["共享助手反馈联系人"] = profile["harness"]["feedback"]
        if (
            work_id != profile["harness"]["feedback"]["project"]
            and profile["harness"]["can_publish"]
        ):
            context["改进建议登记"] = (
                "在原项目登记会议建议时，可关联本人在共享助手项目发布的对应组件版本及回执。"
            )
    if "growth" in _meta(db, "normal_config"):
        context["项目资料说明"] = (
            "项目文档和项目空间文件供本项目成员后续查阅，个人文件默认私有。"
            "按委托范围决定是否复用或留存工作成果，引用资料时可注明具体版本。"
            "检索到的文件和文档只有目录信息，核对内容需读取正文。"
        )
    if "practice_review" in profile["harness"]:
        context["项目共享经验"] = dict(
            维护人=profile["harness"]["practice_review"][work_id],
            范围="按项目编号或主题查阅。可复用做法由员工提议，经其他维护人审阅后才入库。"
            "单次业务记录保存在项目资料中。待审建议须先查阅内容，按委托和依据决定是否处理。",
        )
    if "requestable_records" in profile:
        context["项目可调取档案（仅目录，回执不含正文）"] = {
            k: v for k, v in profile["requestable_records"].items() if v["project"] == work_id
        }
    task = (
        "读取资料时直接使用目录或检索返回的完整 ref。R 开头的资料需精确版本。"
        "他人发来的链接不授予权限，无法读取时可以请持有人共享获准内容。"
        "same_body_as 表示正文与本次委托中指定的工具调用结果相同。"
        "先核实可见目录，避免反复猜路径和版本。通知和标题仅为线索。\n岗位与可用资料："
        + encode(context)
        + "\n员工委托："
        + request
    )
    try:
        answer = run_agent(
            template,
            task,
            Observations(db, model, records, incoming),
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
