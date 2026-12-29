"""Chat-completion transport and native TinyAgent generation for Morpheus."""

from __future__ import annotations

import json
import os
import re
import time
from collections import Counter
from http.client import IncompleteRead, RemoteDisconnected
from pathlib import Path
from ssl import SSLCertVerificationError, SSLEOFError
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from dotenv import load_dotenv
from illustrated_agents import Memory, NativeReAct, NativeTools, Response, TinyAgent

from morpheus.simulation.metrics import transport_attempt, transport_backoff

from .experiment import EXTERNAL_MODELS, OFFICIAL_MODELS, PRIMARY, provider, resolve
from .stream import read_relay_response

load_dotenv(Path(__file__).resolve().parents[3] / ".env")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# Do not forward bearer headers elsewhere, including via system HTTP proxies.
urlopen = build_opener(ProxyHandler({}), _NoRedirect()).open


def _experiment_model(model):
    if model in EXTERNAL_MODELS:
        return True
    # A mistyped external ID must never be sent to a different provider.
    base = os.environ.get("DEEPSEEK_BASE_URL", "").strip().rstrip("/")
    standalone = base in {"", "https://api.deepseek.com", "https://api.deepseek.com/v1"}
    if model == PRIMARY:
        return not standalone
    if not standalone or model not in OFFICIAL_MODELS:
        raise ValueError("Unregistered model for generation")
    return False


def harness_text_provenance(model=None) -> dict[str, str | None]:
    """Return provider identity for a resolved TinyAgent model."""

    name = model_name(model)
    routed = _experiment_model(name)
    return {
        "agent_provider": provider(name) if routed else "deepseek-official",
        "agent_model": name,
        "agent_reasoning_effort": "low"
        if routed
        else (None if _thinking_disabled() else reasoning_effort()),
    }


def model_name(override=None):
    return (override or os.environ.get("DEEPSEEK_MODEL") or "deepseek-v4.1-flash").strip()


def reasoning_effort():
    return (os.environ.get("DEEPSEEK_REASONING_EFFORT") or "low").strip().lower()


def _thinking_disabled():
    return reasoning_effort() in {"", "disabled", "none", "off"}


def chat_endpoint():
    """Only validated official DeepSeek origins may receive the standalone key."""
    base = os.environ.get("DEEPSEEK_BASE_URL", "").strip().rstrip("/") or "https://api.deepseek.com"
    if base not in {"https://api.deepseek.com", "https://api.deepseek.com/v1"}:
        raise ValueError("Expected official DeepSeek origin or /v1")
    return base + "/chat/completions"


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
        if (
            not isinstance(fn, dict)
            or not isinstance(fn.get("name"), str)
            or not fn["name"].strip()
        ):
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


class RelayUnavailable(RuntimeError):
    """A temporary relay failure exhausted this decision's transport retries."""


class RelayCertificateError(RelayUnavailable):
    """The relay failed TLS verification. Never accept an unverified response."""


class RelayTurnRejected(RuntimeError):
    """A metered relay overrun. No text or proposed calls survive rejection."""

    def __init__(self, total_tokens=None):
        super().__init__("relay_output_limit")
        self.total_tokens = total_tokens


class ModelLengthError(ValueError):
    """A complete wire response with an incomplete decision. Never retain its text."""

    def __init__(self, total_tokens=None):
        super().__init__("Model response reached its output length limit")
        self.total_tokens = total_tokens


def _total_tokens(payload, limit=None):
    usage = payload.get("usage")
    if usage is not None and not isinstance(usage, dict):
        raise ValueError("Invalid model usage")
    total = (usage or {}).get("total_tokens")
    if total is not None and (type(total) is not int or total < 1):
        raise ValueError("Invalid model token count")
    generated = (usage or {}).get("completion_tokens")
    if generated is not None and (
        type(generated) is not int or generated < 0 or (limit is not None and generated > limit)
    ):
        raise ValueError("Invalid model completion token count")
    return total


def _external_reply(payload, model, limit=None):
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
    if choice.get("finish_reason") == "length":
        # Even a well-formed first tool may have unfinished siblings.
        raise ModelLengthError(_total_tokens(payload, limit))
    if choice.get("finish_reason") not in ("stop", "tool_calls"):
        raise ValueError("Incomplete external model response")
    calls = message.get("tool_calls")
    calls = _native_calls([] if calls is None else calls)
    if not calls and choice["finish_reason"] == "tool_calls":
        raise ValueError("Missing native tool calls")
    content = message.get("content")
    if isinstance(content, list):
        if not all(
            isinstance(part, dict)
            and part.get("type") == "text"
            and isinstance(part.get("text"), str)
            for part in content
        ):
            raise ValueError("Invalid external text part")
        content = "".join(part["text"] for part in content)
    if content is not None and not isinstance(content, str):
        raise ValueError("Invalid external text")
    return dict(message, content=content or "", tool_calls=calls)


class DeepSeekModel:
    def __init__(self, model=None, temperature=0, *, thinking=None, max_tokens=32768):
        if type(max_tokens) is not int or max_tokens < 1:
            raise ValueError("Expected a positive output limit")
        self.model = model_name(model)
        self.temperature = temperature
        self.thinking = thinking
        self.max_tokens = max_tokens

    def generate(self, messages, tools=None, *, max_tokens=None, response_format=None):
        if max_tokens is not None and (type(max_tokens) is not int or max_tokens < 1):
            raise ValueError("Expected a positive output limit")
        limit = self.max_tokens if max_tokens is None else min(self.max_tokens, max_tokens)
        routed = _experiment_model(self.model)
        if routed:
            try:
                route = resolve(self.model)
            except ValueError as exc:
                raise RuntimeError(str(exc)) from None
            key, endpoint = route.key, route.endpoint
        else:
            key = os.environ.get("DEEPSEEK_API_KEY")
            if not key:
                raise RuntimeError("Set DEEPSEEK_API_KEY for the DeepSeek API")
            endpoint = chat_endpoint()
        body = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
            "max_tokens": limit,
        }
        if response_format is not None:
            if tools:
                raise ValueError("A structured decision cannot issue tools")
            body["response_format"] = response_format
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
        request = Request(
            endpoint,
            data=json.dumps(body).encode(),
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        )
        streaming = False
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
                with (
                    transport_attempt(streaming),
                    urlopen(request, timeout=90 if external else 180) as response,
                ):
                    payload = (
                        read_relay_response(response, self.model, limit)
                        if streaming
                        else json.load(response)
                    )
                break
            except HTTPError as exc:
                exc.close()
                if exc.code not in retryable or attempt >= max_attempts - 1:
                    if external and exc.code in retryable:
                        raise RelayUnavailable(f"Model API returned HTTP {exc.code}") from None
                    raise RuntimeError(f"Model API returned HTTP {exc.code}") from None
                # A 403 from the gateway has been a short upstream refusal, not a bad key.
                delay = 120 if exc.code == 403 else 60
                wait = min(delay, 2**attempt)
                transport_backoff(wait)
                time.sleep(wait)
            except (URLError, TimeoutError, OSError, IncompleteRead) as exc:
                if attempt == connection_attempts - 1:
                    error = f"Model API connection failed ({type(exc).__name__})"
                    cause = getattr(exc, "reason", exc)
                    if external and isinstance(cause, SSLCertVerificationError):
                        raise RelayCertificateError("Relay TLS verification failed") from None
                    if external and isinstance(
                        cause,
                        (TimeoutError, ConnectionError, SSLEOFError, IncompleteRead),
                    ):
                        raise RelayUnavailable(error) from None
                    raise RuntimeError(error) from None
                # Keep the same request and retry count. Only a stalled response
                # on ModelFlare warrants negotiating a different wire format.
                if (
                    external
                    and not streaming
                    and isinstance(exc, (RemoteDisconnected, IncompleteRead, TimeoutError))
                ):
                    streaming = True
                    body.update(stream=True, stream_options={"include_usage": True})
                    request = Request(
                        endpoint,
                        data=json.dumps(body).encode(),
                        headers={
                            "Authorization": f"Bearer {key}",
                            "Content-Type": "application/json",
                            "Accept": "text/event-stream",
                        },
                    )
                wait = min(120, 2**attempt)
                transport_backoff(wait)
                time.sleep(wait)
            except (UnicodeDecodeError, json.JSONDecodeError):
                raise ValueError("Invalid model response JSON") from None
        if payload is None:
            raise RuntimeError("Model API connection failed")
        if external:
            message = _external_reply(payload, self.model, limit)
        else:
            choices = payload.get("choices") if isinstance(payload, dict) else None
            if (
                not isinstance(choices, list)
                or len(choices) != 1
                or not isinstance(choices[0], dict)
                or payload.get("error")
            ):
                raise ValueError("Expected one model decision")
            choice = choices[0]
            if choice.get("finish_reason") == "length":
                raise ModelLengthError(_total_tokens(payload, limit))
            message = choice.get("message")
            if not isinstance(message, dict) or message.get("role", "assistant") != "assistant":
                raise ValueError("Invalid assistant message")
            if choice.get("finish_reason") not in {"stop", "tool_calls"}:
                raise ValueError("Incomplete model response")
            if message.get("content") is not None and not isinstance(message["content"], str):
                raise ValueError("Invalid assistant content")
            if choice["finish_reason"] == "tool_calls" and not message.get("tool_calls"):
                raise ValueError("Missing native tool calls")
        if message.get("function_call"):
            raise ValueError("Expected native tool calls")
        calls = message.get("tool_calls")
        if calls is None:
            calls = []
        if not external:
            calls = _native_calls(calls)
        # TinyAgent 0.1.1 consumes one call per step. Never drop a sibling call.
        metadata = {}
        tokens = _total_tokens(payload, limit)
        if tokens is not None:
            metadata["total_tokens"] = tokens
        if external and payload.get("model"):
            metadata["backend"] = payload["model"]
        if message.get("reasoning_content"):
            metadata["reasoning_content"] = message["reasoning_content"]
        if len(calls) > 1:
            metadata["remaining"] = calls[1:]
            return Response(
                content=message.get("content") or "", tool_call=calls[0], metadata=metadata
            )
        return Response(
            content=message.get("content") or "",
            tool_call=calls[0] if calls else None,
            metadata=metadata or None,
        )


# A relay may print a fenced pseudo-call despite returning a normal stop.
# Such text is never dispatched, even when it resembles a registered tool.
_TOOL_MARKUP = re.compile(r"<｜DSML｜|<tool_call>|^\s*```[ \t]*tool_calls?\b", re.I | re.M)


def _model_context(history):
    """Refer back to identical versioned bodies already shown in an earlier model turn."""
    # The full transcript stays intact. Never infer equality from a title or a version alone.
    projected = list(history)
    counts = Counter(m["tool_call_id"] for m in history if m["role"] == "tool")
    first, calls = {}, {}
    for index, message in enumerate(history):
        if message["role"] == "assistant":
            batch = index
            calls = {c["id"]: c["function"]["name"] for c in message.get("tool_calls", ())}
        if message["role"] != "tool":
            continue
        key = message["tool_call_id"]
        operation = calls.get(key)
        if operation not in {"read", "search"} or counts[key] != 1:
            continue
        try:
            value = json.loads(message["content"])
        except (TypeError, ValueError):
            continue
        if not isinstance(value, dict) or "error" in value:
            continue
        parts = value.get("hits") if operation == "search" else [value]
        if not isinstance(parts, list):
            continue
        changed = False
        for item in parts:
            if not isinstance(item, dict) or "error" in item or "same_body_as" in item:
                continue
            ref = item.get("ref")
            if not isinstance(ref, str) or not re.search(r"@[1-9][0-9]*$", ref):
                continue
            field = {"file": "text", "doc": "body"}.get(ref.partition(":")[0], "content")
            body = item.get(field)
            if not isinstance(body, str):
                continue
            prior_batch, prior_id = first.setdefault((ref, body), (batch, key))
            if prior_batch < batch and len(body) > len(prior_id) + len("same_body_as"):
                del item[field]
                item["same_body_as"] = prior_id
                changed = True
        if changed:
            content = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            if len(content) < len(message["content"]):
                projected[index] = dict(message, content=content)
    return projected


class SerialCalls:
    """Bridge one native batch to TinyAgent's single-action steps in provider order."""

    SHORT_REPORT_TOKENS = 1024

    def __init__(self, model):
        self.model = model
        self.calls = 0
        self.pending = []
        self.history = []
        self.consumed = 0
        self.ending = "model"
        self.length_limited = False

    def _turn(self, tools):
        try:
            result = self.model.generate(_model_context(self.history), tools=tools)
        except ModelLengthError:
            if not tools:
                raise
            # A truncated batch never enters history and never authorizes a tool.
            self.length_limited = True
            self.ending = "output_length"
            self.history.append(
                {
                    "role": "user",
                    "content": "An incomplete response was discarded. Summarize prior observations briefly without requesting tools.",
                }
            )
            result = self.model.generate(
                _model_context(self.history), tools=None, max_tokens=self.SHORT_REPORT_TOKENS
            )
            tools = None
        if result.tool_call:
            if not tools:
                raise ValueError("Unexpected tool call during a text-only turn")
        elif (result.metadata or {}).get("remaining"):
            raise ValueError("Missing first native tool call")
        elif not isinstance(result.content, str) or not result.content.strip():
            raise ValueError("Missing model answer")
        elif _TOOL_MARKUP.search(result.content):
            raise ValueError("Unexecuted tool markup in the model answer")
        return result

    def generate(self, messages, tools=None):
        if self.pending:
            return Response(content="", tool_call=self.pending.pop(0))
        # Keep one assistant turn per batch, then each observation keyed by call ID.
        self.history.extend(row for row in messages[self.consumed :] if row["role"] != "assistant")
        self.consumed = len(messages)
        result = self._turn(tools)
        turn = {"role": "assistant", "content": result.content}
        metadata = result.metadata or {}
        if metadata.get("reasoning_content"):
            turn["reasoning_content"] = metadata["reasoning_content"]
        if result.tool_call:
            batch = _native_calls([result.tool_call, *metadata.get("remaining", ())])
            self.pending = batch[1:]
            self.calls += len(batch)
            turn["tool_calls"] = batch
            result = Response(content=result.content, tool_call=batch[0], metadata=result.metadata)
        self.history.append(turn)
        return result


class _StructuredTools(NativeTools):
    """Keep native tools and permissions, encode structured receipts as JSON on the wire."""

    def __init__(self, tools):
        super().__init__(requires_approval=tools.requires_approval)
        self.registry = tools.registry

    @property
    def schemas(self):
        schemas = super().schemas
        for spec in schemas:
            params = spec["function"]["parameters"]
            if not params["properties"]:
                params["additionalProperties"] = False
        return schemas

    def observation(self, result):
        if isinstance(result, str):
            return "tool", result
        return "tool", json.dumps(
            result, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        )


class ToolMemory(Memory):
    def add(self, role, content, tool_call=None, **kwargs):
        if role == "tool":
            previous = self.messages[-1]["tool_calls"][0]
            self.messages.append({"role": role, "content": content, "tool_call_id": previous["id"]})
        else:
            super().add(role, content, tool_call=tool_call, **kwargs)


def run_agent(system, task, model, *, tools=None, transcript=None, execution=None):
    """End on a model answer or an error, regardless of the number of tool calls."""
    llm = SerialCalls(model)
    if tools is None:
        tools = NativeTools()
    elif type(tools) is NativeTools:
        tools = _StructuredTools(tools)
    agent = TinyAgent(
        llm=llm,
        memory=ToolMemory(),
        tools=tools,
        planner=NativeReAct(),
        display=lambda *_: None,
    )
    agent.memory.messages[0]["content"] += "\n" + system
    # TinyAgent 0.1.1's run() unconditionally iterates range(planner.max_steps).
    # Use its native step primitive so even a multi-call response finishes in order.
    agent.memory.add("user", task)
    agent.trajectory.initialize(task)
    try:
        while True:
            answer = agent._step()
            if answer is not None:
                return answer
    finally:
        if transcript is not None:
            transcript.extend(
                {k: v for k, v in row.items() if k != "reasoning_content"} for row in llm.history
            )
        if execution is not None:
            execution.update(ending=llm.ending, calls=llm.calls, length_limited=llm.length_limited)
