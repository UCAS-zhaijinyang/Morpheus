"""The TinyAgent runtime used by every Morpheus model interaction.

This module is the single model boundary for Morpheus-Harness.  The small
provenance and text-turn helpers live here as well so planning, schedule
generation, and activity execution cannot silently fall back to a second
runtime.
"""
from __future__ import annotations

import json
import os
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from illustrated_agents import Memory, NativeReAct, NativeTools, Response, TinyAgent

ENDPOINT = "https://api.deepseek.com/chat/completions"


def _stub_enabled() -> bool:
    """Return whether deterministic TinyAgent replay is explicitly enabled."""

    # Import lazily.  The runtime is also used by small tooling and tests that
    # do not need the full Morpheus configuration module.
    try:
        import morpheus.cli.context as config

        configured = getattr(config, "harness_stub_mode", False)
    except ImportError:
        configured = False
    return bool(
        configured
        or os.environ.get("MORPHEUS_HARNESS_STUB", "").lower()
        in {"1", "true", "yes"}
    )


def harness_text_backend() -> str:
    """Return the backend identity written to run manifests."""

    return "tinyagent_stub" if _stub_enabled() else "tinyagent"


def harness_text_provenance(model=None) -> dict[str, str | None]:
    """Return provider identity for a resolved TinyAgent model."""

    return {
        "agent_provider": "deepseek-official",
        "agent_model": model_name(model),
        "agent_reasoning_effort": None,
    }


def model_name(override=None):
    return (override or os.environ.get("DEEPSEEK_MODEL") or "deepseek-v4-flash").strip()


class DeepSeekModel:
    def __init__(self, model=None, temperature=0):
        self.model = model_name(model)
        self.temperature = temperature

    def generate(self, messages, tools=None):
        key = os.environ.get("DEEPSEEK_API_KEY")
        if not key:
            raise RuntimeError("Set DEEPSEEK_API_KEY for the official DeepSeek API")
        body = {"model": self.model, "messages": messages, "temperature": self.temperature,
                "max_tokens": 16384, "thinking": {"type": "disabled"}}
        if tools:
            body["tools"] = tools
        request = Request(ENDPOINT, data=json.dumps(body).encode(), headers={
            "Authorization": f"Bearer {key}", "Content-Type": "application/json"})
        payload = None
        for attempt in range(6):
            try:
                with urlopen(request, timeout=180) as response:
                    payload = json.load(response)
                break
            except HTTPError as exc:
                if exc.code not in {429, 500, 502, 503, 504} or attempt == 5:
                    raise RuntimeError(f"Official DeepSeek API returned HTTP {exc.code}") from None
                time.sleep(min(60, 2 ** attempt))
            except (URLError, TimeoutError, OSError) as exc:
                if attempt == 5:
                    reason = getattr(exc, "reason", exc)
                    raise RuntimeError(
                        f"Official DeepSeek API connection failed ({type(exc).__name__}: {reason})"
                    ) from None
                time.sleep(min(60, 2 ** attempt))
        if payload is None:
            raise RuntimeError("Official DeepSeek API connection failed")
        choice = payload["choices"][0]
        message = choice["message"]
        calls = message.get("tool_calls") or []
        if choice["finish_reason"] not in {"stop", "tool_calls"}:
            raise ValueError(f"Incomplete DeepSeek response ({choice['finish_reason']})")
        # TinyAgent 0.1.1 consumes one call per step. Never drop a sibling call.
        if len(calls) > 1:
            return Response(content=message.get("content") or "", tool_call=calls[0],
                            metadata={"remaining": calls[1:]})
        return Response(content=message.get("content") or "", tool_call=calls[0] if calls else None)


class SerialCalls:
    """Deliver a provider batch in order within TinyAgent's single-call step protocol."""
    def __init__(self, model):
        self.model = model
        self.pending = []
        self.history = []
        self.consumed = 0

    def generate(self, messages, tools=None):
        if self.pending:
            return Response(content="", tool_call=self.pending.pop(0))
        # TinyAgent represents each call as a separate assistant turn. Reconstruct
        # the provider's original batch and append every corresponding observation.
        self.history.extend(row for row in messages[self.consumed:] if row["role"] != "assistant")
        self.consumed = len(messages)
        result = self.model.generate(self.history, tools=tools)
        turn = {"role": "assistant", "content": result.content}
        if result.tool_call:
            self.pending = list((result.metadata or {}).get("remaining", ()))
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


def run_agent(system, task, model, *, tools=None, max_steps=1, transcript=None):
    agent = TinyAgent(llm=SerialCalls(model), memory=ToolMemory(),
                      tools=tools if tools is not None else NativeTools(),
                      planner=NativeReAct(max_steps=max_steps), display=lambda *_: None)
    agent.memory.messages[0]["content"] += "\n" + system
    answer = agent.run(task)
    steps = agent.trajectory.runs[-1]["steps"]
    if not steps or steps[-1].answer is None or not isinstance(answer, str) or not answer.strip():
        raise RuntimeError("TinyAgent did not complete the activity within the step budget")
    if transcript is not None:
        transcript.extend(agent.llm.history)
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
) -> str:
    """Run a text-only turn through TinyAgent's official model adapter."""

    if _stub_enabled():
        return stub_response if stub_response is not None else _stub_answer(role, user_prompt)
    return run_agent(
        system_prompt,
        user_prompt,
        DeepSeekModel(model, temperature),
        max_steps=1,
    )
