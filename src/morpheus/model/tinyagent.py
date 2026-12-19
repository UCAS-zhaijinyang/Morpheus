"""The TinyAgent runtime used by every Morpheus model interaction.

This module is the single model boundary for Morpheus-Harness.  The small
provenance and text-turn helpers live here as well so planning, schedule
generation, and activity execution cannot silently fall back to a second
runtime.
"""
from __future__ import annotations

import json
import os
import re
import time
from http.client import IncompleteRead
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from dotenv import load_dotenv
from illustrated_agents import Memory, NativeReAct, NativeTools, Response, TinyAgent

from .experiment import EXTERNAL_MODELS, JUDGES, PRIMARY, provider, resolve

load_dotenv(Path(__file__).resolve().parents[3] / ".env")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# Do not forward bearer headers elsewhere, including via system HTTP proxies.
urlopen = build_opener(ProxyHandler({}), _NoRedirect()).open


def _experiment_model(model):
    if model in EXTERNAL_MODELS:
        return True
    # A mistyped external ID must never send the activity to the internal gateway.
    base = os.environ.get("DEEPSEEK_BASE_URL", "").strip().rstrip("/")
    standalone = base in {"", "https://api.deepseek.com", "https://api.deepseek.com/v1"}
    if model == PRIMARY:
        return not standalone
    if (
        not standalone
        or model in JUDGES
        or model.lower() in {m.lower() for m in EXTERNAL_MODELS}
        or not model.startswith("deepseek-")
    ):
        raise ValueError("Unregistered model for generation")
    return False


def _stub_enabled() -> bool:
    """Return whether deterministic TinyAgent replay is explicitly enabled."""

    return os.environ.get("MORPHEUS_HARNESS_STUB", "").lower() in {"1", "true", "yes"}


def harness_text_backend() -> str:
    """Return the backend identity written to run manifests."""

    return "tinyagent_stub" if _stub_enabled() else "tinyagent"


def harness_text_provenance(model=None) -> dict[str, str | None]:
    """Return provider identity for a resolved TinyAgent model."""

    name = model_name(model)
    routed = _experiment_model(name)
    return {
        "agent_provider": provider(name, "generation") if routed else "deepseek-official",
        "agent_model": name,
        "agent_reasoning_effort": "low" if routed else (None if _thinking_disabled() else reasoning_effort()),
    }


def model_name(override=None):
    return (override or os.environ.get("DEEPSEEK_MODEL") or "deepseek-v4.1-flash").strip()


def reasoning_effort():
    return (os.environ.get("DEEPSEEK_REASONING_EFFORT") or "low").strip().lower()


def _thinking_disabled():
    return reasoning_effort() in {"", "disabled", "none", "off"}


def chat_endpoint():
    """Chat-completions URL. A bare gateway origin uses its OpenAI-compatible /v1 path."""
    raw = (os.environ.get("DEEPSEEK_BASE_URL") or "").strip().rstrip("/") or "https://api.deepseek.com"
    if raw.endswith("/chat/completions"):
        return raw
    if raw.endswith("/v1") or raw.endswith("://api.deepseek.com") or raw.endswith("api.deepseek.com"):
        return raw + "/chat/completions"
    return raw + "/v1/chat/completions"


def _native_calls(calls):
    """Check the complete provider batch before TinyAgent dispatches its first call."""
    if not isinstance(calls, list):
        raise ValueError("Invalid tool call batch")
    result, seen = [], set()
    for call in calls:
        if not isinstance(call, dict) or call.get("type", "function") != "function":
            raise ValueError("Invalid tool call")
        identifier, fn = call.get("id"), call.get("function")
        if not isinstance(identifier, str) or not identifier.strip() or identifier in seen:
            raise ValueError("Missing or duplicate tool call ID")
        seen.add(identifier)
        if not isinstance(fn, dict) or not isinstance(fn.get("name"), str) or not fn["name"].strip():
            raise ValueError("Missing tool function")
        raw = fn.get("arguments")
        try:
            # Some compatible providers send an object, while the chat API
            # expects the next turn to reference a JSON-encoded argument string.
            args = json.loads(raw) if isinstance(raw, str) else raw
            if not isinstance(args, dict):
                raise ValueError
            encoded = json.dumps(args, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        except (TypeError, ValueError, RecursionError):
            raise ValueError("Invalid tool argument object") from None
        function = dict(fn, arguments=raw if isinstance(raw, str) else encoded)
        result.append(dict(call, type="function", function=function))
    return result


def _external_reply(payload, model):
    """Normalize only transport differences, preserving provider order and IDs."""
    if not isinstance(payload, dict) or payload.get("error"):
        raise ValueError("Invalid external model response")
    backend = payload.get("model")
    if not isinstance(backend, str) or backend.casefold() != model.casefold():
        raise ValueError("Unexpected external model identity")
    choices = payload.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        raise ValueError("Expected one model decision")
    choice = choices[0]
    message = choice.get("message")
    if not isinstance(message, dict) or message.get("role", "assistant") != "assistant":
        raise ValueError("Invalid external assistant message")
    if choice.get("finish_reason") not in ("stop", "tool_calls"):
        raise ValueError("Incomplete external model response")
    calls = message.get("tool_calls")
    calls = _native_calls([] if calls is None else calls)
    if not calls and choice["finish_reason"] == "tool_calls":
        raise ValueError("Missing native tool calls")
    content = message.get("content")
    if isinstance(content, list):
        if not all(isinstance(part, dict) and part.get("type") == "text"
                   and isinstance(part.get("text"), str) for part in content):
            raise ValueError("Invalid external text part")
        content = "".join(part["text"] for part in content)
    if content is not None and not isinstance(content, str):
        raise ValueError("Invalid external text")
    return dict(message, content=content or "", tool_calls=calls)


class DeepSeekModel:
    def __init__(self, model=None, temperature=0, *, thinking=None, max_tokens=32768):
        self.model = model_name(model)
        self.temperature = temperature
        self.thinking = thinking
        self.max_tokens = max_tokens

    def generate(self, messages, tools=None):
        routed = _experiment_model(self.model)
        if routed:
            try:
                route = resolve(self.model, "generation")
            except ValueError as exc:
                raise RuntimeError(str(exc)) from None
            key, endpoint = route.key, route.endpoint
        else:
            key = os.environ.get("DEEPSEEK_API_KEY")
            if not key:
                raise RuntimeError("Set DEEPSEEK_API_KEY for the DeepSeek API")
            endpoint = chat_endpoint()
        body = {"model": self.model, "messages": messages, "temperature": self.temperature,
                "max_tokens": self.max_tokens}
        thinking_off = self.thinking is False or (self.thinking is None and _thinking_disabled())
        external = self.model in EXTERNAL_MODELS
        if external:
            # OpenAI-compatible gateways do not share DeepSeek's thinking object.
            body["reasoning_effort"] = "low"
        elif thinking_off:
            body["thinking"] = {"type": "disabled"}
        else:
            body["thinking"] = {"type": "enabled"}
            body["reasoning_effort"] = "low" if routed else reasoning_effort()
        if tools:
            body["tools"] = tools
        request = Request(endpoint, data=json.dumps(body).encode(), headers={
            "Authorization": f"Bearer {key}", "Content-Type": "application/json"})
        payload = None
        retryable = {429, 500, 502, 503, 504}
        if not routed:
            retryable.add(403)
        # Count HTTP and transport failures against the same relay retry limit.
        # The internal gateway retains its separate long-horizon recovery policy.
        max_attempts = 3 if external else 12
        connection_attempts = 3 if external else 96
        for attempt in range(connection_attempts):
            try:
                with urlopen(request, timeout=90 if external else 180) as response:
                    payload = json.load(response)
                break
            except HTTPError as exc:
                exc.close()
                if exc.code not in retryable or attempt >= max_attempts - 1:
                    raise RuntimeError(f"Model API returned HTTP {exc.code}") from None
                # A 403 from the gateway has been a short upstream refusal, not a bad key.
                delay = 120 if exc.code == 403 else 60
                time.sleep(min(delay, 2 ** attempt))
            except (URLError, TimeoutError, OSError, IncompleteRead) as exc:
                if attempt == connection_attempts - 1:
                    raise RuntimeError(
                        f"Model API connection failed ({type(exc).__name__})"
                    ) from None
                time.sleep(min(120, 2 ** attempt))
            except (UnicodeDecodeError, json.JSONDecodeError):
                raise ValueError("Invalid model response JSON") from None
        if payload is None:
            raise RuntimeError("Model API connection failed")
        if external:
            message = _external_reply(payload, self.model)
        else:
            choice = payload["choices"][0]
            message = choice["message"]
            if choice["finish_reason"] not in {"stop", "tool_calls"}:
                raise ValueError(f"Incomplete model response ({choice['finish_reason']})")
        calls = message.get("tool_calls") or []
        # TinyAgent 0.1.1 consumes one call per step. Never drop a sibling call.
        metadata = {}
        usage = payload.get("usage")
        if usage is not None and not isinstance(usage, dict):
            raise ValueError("Invalid model usage")
        if (usage or {}).get("total_tokens") is not None:
            tokens = usage["total_tokens"]
            if type(tokens) is not int or tokens < 1:
                raise ValueError("Invalid model token count")
            metadata["total_tokens"] = tokens
        if external and payload.get("model"):
            metadata["backend"] = payload["model"]
        if message.get("reasoning_content"):
            metadata["reasoning_content"] = message["reasoning_content"]
        if len(calls) > 1:
            metadata["remaining"] = calls[1:]
            return Response(content=message.get("content") or "", tool_call=calls[0], metadata=metadata)
        return Response(content=message.get("content") or "", tool_call=calls[0] if calls else None,
                        metadata=metadata or None)


# A relay may print a fenced pseudo-call despite returning a normal stop.
# Such text is never dispatched, even when it resembles a registered tool.
_TOOL_MARKUP = re.compile(r"<｜DSML｜|<tool_call>|^\s*```[ \t]*tool_calls?\b", re.I | re.M)


class SerialCalls:
    """Deliver a provider batch in order within TinyAgent's single-call step protocol."""
    # A single reply may contain several calls. Bound overrun before dispatching
    # any part of an oversized batch, and leave room for a final text turn.
    MAX_BATCH = 64
    # A rejected text answer never authorizes a tool invocation. Re-ask only
    # for the report, through the same metered, replayable provider.
    REPORT_RETRIES = 2

    def __init__(self, model, *, tool_budget=None, before_turn=None):
        self.model = model
        self.tool_budget = tool_budget
        self.before_turn = before_turn
        self.calls = 0
        self.pending = []
        self.history = []
        self.consumed = 0
        self.ending = "model"
        self.report_retries = 0

    def _validated_turn(self, tools, final):
        result = self.model.generate(self.history, tools=None if final else tools)
        if self.tool_budget is None:
            return result
        for attempt in range(self.REPORT_RETRIES + 1):
            if result.tool_call:
                if not final and not attempt:
                    return result
                error = "Unexpected tool call during text-only finalization"
            elif _TOOL_MARKUP.search(result.content or ""):
                error = "Unexecuted tool markup in the final model answer"
            elif not (result.content or "").strip():
                error = "TinyAgent did not provide a final answer"
            else:
                return result
            if attempt == self.REPORT_RETRIES:
                raise RuntimeError(error)
            self.report_retries += 1
            if not final:
                self.ending = "report_repair"
            # Keep the rejected reply in the private decision tape only. In
            # particular, never feed its proposed actions back as observations.
            reminder = (
                "The previous response was rejected. No action in it was executed. "
                "Report only results confirmed by the recorded observations and "
                "identify outstanding work. Use ordinary prose without tool syntax."
                if not attempt else
                "Answer in two short sentences. What was confirmed? What remains "
                "unresolved? Do not include code, tags, or function calls."
            )
            if final:
                self.history[-1] = {
                    "role": "user",
                    "content": self.history[-1]["content"] + " " + reminder,
                }
            else:
                self.history.append({"role": "user", "content": reminder})
            final = True
            result = self.model.generate(self.history, tools=None)

    def generate(self, messages, tools=None):
        if self.pending:
            return Response(content="", tool_call=self.pending.pop(0))
        # TinyAgent represents each call as a separate assistant turn. Reconstruct
        # the provider's original batch and append every corresponding observation.
        self.history.extend(row for row in messages[self.consumed:] if row["role"] != "assistant")
        self.consumed = len(messages)
        exhausted = self.tool_budget is not None and self.calls >= self.tool_budget
        stop = None if exhausted or self.before_turn is None else self.before_turn()
        final = exhausted or bool(stop)
        if final:
            self.ending = "tool_budget" if exhausted else "caller_stop"
            reason = ("The tool budget is exhausted." if exhausted else
                      stop if isinstance(stop, str) else
                      "Two complete batches returned no new evidence or state change.")
            self.history.append({
                "role": "user",
                "content": reason + " End the activity now. Give a plain-text "
                           "answer using the recorded results only. State any unresolved work. "
                           "Cover the original request and any follow-up separately. "
                           "Do not request, simulate or format additional tool calls.",
            })
        result = self._validated_turn(tools, final)
        turn = {"role": "assistant", "content": result.content}
        reasoning = (result.metadata or {}).get("reasoning_content")
        if reasoning:
            turn["reasoning_content"] = reasoning
        if result.tool_call:
            self.pending = list((result.metadata or {}).get("remaining", ()))
            batch = 1 + len(self.pending)
            if self.tool_budget is not None and batch > self.MAX_BATCH:
                raise RuntimeError("Tool batch exceeds the per-response limit")
            self.calls += batch
            turn["tool_calls"] = [result.tool_call, *self.pending]
        self.history.append(turn)
        return result


class ToolMemory(Memory):
    def add(self, role, content, tool_call=None, **kwargs):
        if role == "tool":
            previous = self.messages[-1]["tool_calls"][0]
            self.messages.append({"role": role, "content": content, "tool_call_id": previous["id"]})
        else:
            super().add(role, content, tool_call=tool_call, **kwargs)


def run_agent(system, task, model, *, tools=None, max_steps=1, transcript=None, prior_messages=(),
              finish_tool_batch=False, before_turn=None, execution=None):
    # Opt in only for workflows that can issue parallel calls. At most
    # max_steps - 1 tools precede the last batch, then one text-only turn.
    llm = SerialCalls(model, tool_budget=max_steps if finish_tool_batch else None,
                      before_turn=before_turn)
    steps_limit = max_steps + SerialCalls.MAX_BATCH if finish_tool_batch else max_steps
    agent = TinyAgent(llm=llm, memory=ToolMemory(),
                      tools=tools if tools is not None else NativeTools(),
                      planner=NativeReAct(max_steps=steps_limit), display=lambda *_: None)
    agent.memory.messages[0]["content"] += "\n" + system
    for message in prior_messages:
        agent.memory.add(message["role"], message["content"])
    if prior_messages:
        # Seed the provider history too. SerialCalls normally reconstructs assistant turns
        # from its own replies, but the acknowledgement came from a separate text turn.
        agent.llm.history = list(agent.memory.messages)
        agent.llm.consumed = len(agent.memory.messages)
    answer = agent.run(task)
    steps = agent.trajectory.runs[-1]["steps"]
    if not steps or steps[-1].answer is None or not isinstance(answer, str) or not answer.strip():
        raise RuntimeError("TinyAgent did not complete the activity within the step budget")
    if transcript is not None:
        transcript.extend(agent.llm.history)
    if execution is not None:
        execution.update(ending=llm.ending, calls=llm.calls, report_retries=llm.report_retries)
    return answer


def _stub_answer(role: str, prompt: str) -> str:
    task = prompt.split("[TASK]", 1)[-1].strip()
    if role == "human_planner":
        return (
            "Intent: complete the employee workflow.\n"
            "Plan:\n"
            "1. Inspect the task context.\n"
            "2. Execute the required steps.\n"
            "3. Verify the result.\n"
            f"Task: {task}"
        )
    return f"Completed the delegated workflow and recorded the result.\nTask: {task}"


def run_text_prompt(
    system_prompt: str,
    user_prompt: str,
    *,
    model=None,
    role: str = "assistant",
    stub_response: str | None = None,
    temperature: float = 0,
    thinking: bool | None = None,
    max_tokens: int = 32768,
) -> str:
    """Run a text-only turn through TinyAgent's official model adapter."""

    if _stub_enabled():
        return stub_response if stub_response is not None else _stub_answer(role, user_prompt)
    return run_agent(
        system_prompt,
        user_prompt,
        DeepSeekModel(model, temperature, thinking=thinking, max_tokens=max_tokens),
        max_steps=1,
    )
