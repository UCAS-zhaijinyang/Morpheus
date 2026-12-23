"""Decode a negotiated ModelFlare recovery response before dispatching any tools."""

from __future__ import annotations

import json
from http.client import IncompleteRead


class RelayStreamInterrupted(IncompleteRead):
    """The relay reported a temporary upstream failure before a final decision."""


class RelayOutputLimit(ValueError):
    """Only the verified token counts survive rejection of an oversized reply."""

    def __init__(self, usage):
        super().__init__("Relay usage exceeds output limit")
        self.usage = {
            k: usage[k] for k in ("prompt_tokens", "completion_tokens", "total_tokens")
        }
        self.usage["prompt_cache_hit_tokens"] = usage.get(
            "prompt_cache_hit_tokens",
            (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0),
        )


class RelayEventError(ValueError):
    """Safe diagnostics for a non-retryable SSE error. Never retain provider text."""

    def __init__(self, category, status, finished):
        super().__init__("Relay stream error event")
        self.diagnostic = dict(category=category, status=status, after_finish=finished)


def _stream_error(frame, finished):
    # Some gateways put a timeout in a 200 SSE response with no HTTP-like code.
    # Only a positively identified transient failure can use the transport budget.
    error = frame["error"]
    fields = error if isinstance(error, dict) else {}
    code = str(fields.get("code") or "")
    status = int(code) if len(code) == 3 and code.isascii() and code.isdigit() else None
    detail = str(error).casefold().replace("_", " ")
    category = "unclassified"
    if status in (401, 402, 403) or any(
        x in detail
        for x in (
            "auth",
            "permission",
            "denied",
            "quota",
            "billing",
            "balance",
            "credit",
            "payment",
            "api key",
            "insufficient",
            "forbidden",
            "鉴权",
            "额度",
            "余额",
            "欠费",
            "权限",
        )
    ):
        category = "access_or_credit"
    elif any(
        x in detail
        for x in (
            "policy",
            "safety",
            "blocked",
            "filter",
            "moderation",
            "refusal",
            "refused",
            "违规",
            "敏感",
            "拒绝",
            "内容安全",
            "审查",
        )
    ):
        category = "policy"
    elif "invalid" in detail or "unsupported" in detail or "context length" in detail:
        category = "invalid_request"
    elif status in {408, 429, 500, 502, 503, 504, 524}:
        category = "temporary"
    elif (
        status is None
        and isinstance(error, dict)
        and any(
            x in detail
            for x in (
                "timed out",
                "timeout",
                "deadline exceeded",
                "unexpected eof",
                "connection reset",
                "broken pipe",
                "upstream disconnect",
                "stream interrupted",
                "service unavailable",
                "server overloaded",
                "超时",
                "连接重置",
            )
        )
    ):
        category = "transport"
    if (
        category in {"temporary", "transport"}
        and not finished
        and frame.get("usage") is None
        and frame.get("choices") in (None, [])
    ):
        raise RelayStreamInterrupted(b"")
    raise RelayEventError(category, status, finished)


def _validate_usage(usage):
    if not isinstance(usage, dict):
        raise ValueError("Missing relay usage")
    prompt = usage.get("prompt_tokens")
    output = usage.get("completion_tokens")
    total = usage.get("total_tokens")
    if (
        type(prompt) is not int
        or prompt < 1
        or type(output) is not int
        or output < 0
        or type(total) is not int
        or total != prompt + output
    ):
        raise ValueError("Invalid relay usage")
    details = usage.get("prompt_tokens_details")
    if details is not None and not isinstance(details, dict):
        raise ValueError("Invalid relay cache usage")
    for cached in (
        usage.get("prompt_cache_hit_tokens", 0),
        (details or {}).get("cached_tokens", 0),
    ):
        if type(cached) is not int or not 0 <= cached <= prompt:
            raise ValueError("Invalid relay cache usage")


def _append(parts, fragment):
    if fragment is not None:
        if not isinstance(fragment, str):
            raise ValueError("Invalid relay text fragment")
        parts.append(fragment)


def _merge_tools(calls, chunks):
    if chunks is None:
        return
    if not isinstance(chunks, list):
        raise ValueError("Invalid relay tool batch")
    for chunk in chunks:
        if not isinstance(chunk, dict) or chunk.get("type", "function") != "function":
            raise ValueError("Invalid relay tool fragment")
        index = chunk.get("index")
        if type(index) is not int or index < 0:
            raise ValueError("Invalid relay tool index")
        call = calls.setdefault(index, {"id": None, "name": [], "arguments": []})
        identifier = chunk.get("id")
        if identifier is not None:
            if not isinstance(identifier, str) or call["id"] not in (None, identifier):
                raise ValueError("Conflicting relay tool ID")
            call["id"] = identifier
        fn = chunk.get("function", {})
        if not isinstance(fn, dict):
            raise ValueError("Invalid relay tool function")
        for key in ("name", "arguments"):
            _append(call[key], fn.get(key))


def _opening_space(frame):
    """Recognize only the relay's first, content-free assistant keepalive."""
    choices = frame.get("choices")
    if (
        not isinstance(choices, list)
        or len(choices) != 1
        or not isinstance(choices[0], dict)
        or frame.get("usage") is not None
        or not isinstance(frame.get("id"), str)
        or not frame["id"]
        or not frame.get("model")
    ):
        return False
    choice = choices[0]
    return (
        type(choice.get("index")) is int
        and choice["index"] == 0
        and choice.get("finish_reason") is None
        and choice.get("delta")
        in (
            {"role": "assistant"},
            {"role": "assistant", "content": ""},
            {"role": "assistant", "content": " "},
        )
        and set(choice) <= {"index", "delta", "finish_reason", "logprobs"}
        and choice.get("logprobs") is None
    )


def _pack(response, model):
    backend = finish = usage = response_id = None
    text, reasoning, calls = [], [], {}
    first = True
    for raw in response:
        line = raw.strip()
        if not line or line.startswith((b":", b"event:")):
            continue
        if not line.startswith(b"data:"):
            raise ValueError("Invalid relay stream record")
        data = line[5:].strip()
        if data == b"[DONE]":
            break
        if not raw.endswith((b"\n", b"\r")):
            raise IncompleteRead(b"")
        frame = json.loads(data)
        if not isinstance(frame, dict):
            raise ValueError("Invalid relay stream response")
        if "model" in frame:
            backend = frame["model"]
            if not isinstance(backend, str) or backend.casefold() != model.casefold():
                raise ValueError("Unexpected external model identity")
        if frame.get("error") is not None:
            if response_id is not None and frame.get("id", response_id) != response_id:
                raise ValueError("Unexpected relay response ID")
            _stream_error(frame, finish is not None)
        # A relay can send an empty or single-space assistant preface while waiting
        # for the upstream to open. Bind the ID to the actual response only.
        # Even this preface must pass the model and error checks above.
        if first and _opening_space(frame):
            first = False
            backend = None
            continue
        first = False
        if "id" in frame:
            uid = frame["id"]
            if not isinstance(uid, str) or not uid or response_id not in (None, uid):
                raise ValueError("Unexpected relay response ID")
            response_id = uid
        choices = frame.get("choices")
        if "choices" not in frame and finish is not None and "usage" in frame:
            choices = []
        if not isinstance(choices, list) or len(choices) > 1:
            raise ValueError("Invalid relay stream choices")
        if choices:
            choice = choices[0]
            if not isinstance(choice, dict) or finish is not None:
                raise ValueError("Unexpected relay stream decision")
            if type(choice.get("index")) is not int or choice["index"] != 0:
                raise ValueError("Invalid relay choice index")
            delta = choice.get("delta", {})
            if (
                not isinstance(delta, dict)
                or delta.get("role", "assistant") != "assistant"
            ):
                raise ValueError("Invalid relay assistant message")
            if delta.get("function_call") is not None:
                raise ValueError("Expected native tool calls")
            _append(text, delta.get("content"))
            _append(reasoning, delta.get("reasoning_content"))
            _merge_tools(calls, delta.get("tool_calls"))
            finish = choice.get("finish_reason")
        # Some providers include running usage. Only terminal accounting counts.
        if finish is not None and frame.get("usage") is not None:
            if usage is not None and usage != frame["usage"]:
                raise ValueError("Conflicting relay usage")
            usage = frame["usage"]
    else:
        # An EOF after a complete-looking tool fragment cannot authorize dispatch.
        raise IncompleteRead(b"")
    if backend is None or finish not in ("stop", "tool_calls", "length"):
        raise ValueError("Incomplete relay stream decision")
    message = {"role": "assistant"}
    if finish != "length":
        if set(calls) != set(range(len(calls))):
            raise ValueError("Non-contiguous relay tool indices")
        message["content"] = "".join(text)
        if reasoning:
            message["reasoning_content"] = "".join(reasoning)
        message["tool_calls"] = [
            {
                "id": calls[i]["id"],
                "type": "function",
                "function": {k: "".join(calls[i][k]) for k in ("name", "arguments")},
            }
            for i in range(len(calls))
        ]
    return {
        "model": backend,
        "choices": [{"finish_reason": finish, "message": message}],
        "usage": usage,
    }


def read_relay_response(response, model, limit):
    """Accept SSE or a normal JSON reply if the relay declined streaming."""
    headers = getattr(response, "headers", {})
    mime = headers.get("Content-Type", "").partition(";")[0].strip().lower()
    if mime == "text/event-stream":
        payload = _pack(response, model)
    elif mime in ("", "application/json"):
        # A metering wrapper can also hand back a decoded JSON byte buffer.
        payload = json.load(response)
    else:
        raise ValueError("Unsupported relay response format")
    if not isinstance(payload, dict):
        raise ValueError("Invalid relay response")
    usage = payload.get("usage")
    _validate_usage(usage)
    if usage["completion_tokens"] > limit:
        # Only an otherwise coherent, attributable reply can be billed as an
        # overrun. An unidentified, filtered or malformed reply stays fatal.
        backend = payload.get("model")
        if not isinstance(backend, str) or backend.casefold() != model.casefold():
            raise ValueError("Unexpected external model identity")
        choices = payload.get("choices")
        if (
            payload.get("error") is not None
            or not isinstance(choices, list)
            or len(choices) != 1
            or not isinstance(choices[0], dict)
            or choices[0].get("finish_reason") not in ("length", "stop", "tool_calls")
            or not isinstance(choices[0].get("message"), dict)
            or choices[0]["message"].get("refusal")
        ):
            raise ValueError("Invalid relay response")
        raise RelayOutputLimit(usage)
    return payload
