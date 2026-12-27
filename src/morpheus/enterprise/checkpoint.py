"""Restart a paid horizon by replaying only complete, identical TinyAgent activities."""

from dataclasses import asdict
from hashlib import sha256
import json
from io import StringIO

from illustrated_agents import Response

from morpheus.model.tinyagent import ModelLengthError, RelayTurnRejected
from . import WORK_CONTEXT
from . import brief
from .audit import encode


def fingerprint(value):
    return sha256(encode(value).encode()).hexdigest()


def _visible(messages):
    return [
        {k: v for k, v in message.items() if k != "reasoning_content"}
        for message in messages
    ]


def request_key(messages, tools, limit):
    """Bind replay and metering to the same visible request and effective output cap."""
    record = [_visible(messages), tools or None]
    if limit is not None:
        record.append({"max_tokens": limit})
    return fingerprint(record)


def _replay_turns(calls):
    # Failed requests are accounting metadata on the following accepted turn.
    # Replay their control flow without ever treating them as model decisions.
    for entry in calls:
        if "relay_overruns" in entry:
            markers = entry["relay_overruns"]
            if not isinstance(markers, list) or not 1 <= len(markers) <= 2:
                raise ValueError("Invalid relay overrun marker")
            for rejected in markers:
                if not isinstance(rejected, dict) or set(rejected) != {"key", "tokens"}:
                    raise ValueError("Invalid relay overrun marker")
                yield rejected, None
        yield None, entry


def plan_key(company, slots, placements, provider):
    return fingerprint(
        [
            company.seed,
            company.industry,
            company.people,
            provider,
            WORK_CONTEXT,
            company.resolve_mentions,
            company.resource_digest,
            *([fingerprint(company.portfolio)] if company.portfolio else []),
            *([company.matrix_version] if company.core_interactions else []),
            *(
                [fingerprint(brief.signature(company, slots))]
                if getattr(company, "evidence_brief", None) else []
            ),
            sorted(company.weekly_goals.items()),
            sorted(company.planning_protocols.items()),
            [asdict(slot) for slot in slots],
            [asdict(p) for p in placements],
            *([company.trial] if getattr(company, "trial", None) else []),
            *(
                [company.agenda.digest(slots), company.agenda.entity_digest(slots)]
                if company.agenda
                else []
            ),
        ]
    )


class Tape:
    """Never store credentials, the provider request body or hidden reasoning."""

    @classmethod
    def activity(cls, log, candidate=None, token_budget=None):
        """Stage a single activity for a later ordered commit, using the same checks."""
        tape = cls.__new__(cls)
        tape.log = log
        tape.prior = (
            StringIO(encode(candidate) + "\n") if candidate is not None else None
        )
        tape.token_budget, tape.reused = token_budget, 0
        return tape

    def __init__(self, run, key, previous=None, *, token_budget=None):
        self.key = key
        self.token_budget = token_budget
        self.prior = None
        self.pending = None
        if previous:
            old = json.loads((previous / "manifest.json").read_text())
            if (
                old.get("protocol") != "enterprise-v1"
                or old.get("agent_backend") != "tinyagent"
            ):
                raise ValueError("resume requires an enterprise model run")
            source = previous / "private/decisions.jsonl"
            self.prior = source.open()
            if json.loads(self.prior.readline()) != {"plan": key}:
                self.prior.close()
                raise ValueError("calendar, organization, placements or model changed")
        self.log = (run / "private/decisions.jsonl").open("x")
        self.log.write(encode({"plan": key}) + "\n")
        self.log.flush()
        self.reused = 0

    def close(self):
        self.log.close()
        if self.prior:
            self.prior.close()

    def begin(self, trace, provider):
        self.trace = trace
        self.tokens = 0
        self.provider = provider
        self.calls = []
        self.overruns = []
        self.pending = None
        if self.prior:
            line = self.prior.readline()
            if line.endswith("\n"):
                row = json.loads(line)
                if (
                    row["trace"] != trace
                    or row["digest"] != fingerprint([trace, row["calls"]])
                    or not row["calls"]
                ):
                    raise ValueError("invalid activity checkpoint")
                self.pending = _replay_turns(row["calls"])
        return self

    def _overrun(self, key, tokens, limit):
        if type(tokens) is not int or tokens <= limit or len(self.overruns) >= 2:
            raise ValueError("Invalid relay overrun marker")
        self.overruns.append({"key": key, "tokens": tokens})
        if self.token_budget is not None:
            self.tokens += tokens
        # SerialCalls already caps recovery at one fresh decision followed by a
        # text-only report. Its budget and prior-change checks still apply.
        raise ModelLengthError(tokens) from None

    def generate(self, messages, tools=None, *, max_tokens=None):
        options = {}
        if max_tokens is not None:
            if type(max_tokens) is not int or max_tokens < 1:
                raise ValueError("Expected a positive output limit")
            options["max_tokens"] = min(
                max_tokens, getattr(self.provider, "max_tokens", max_tokens)
            )
        limit = options.get("max_tokens", getattr(self.provider, "max_tokens", None))
        key = request_key(messages, tools, limit)
        recoverable = (
            getattr(self.provider, "model", None) == "glm-5.3-flash"
            and limit is not None
            and self.calls
            and any(m["role"] == "tool" for m in messages)
            and (tools or max_tokens is None)
        )
        if self.pending is None:
            # Preserve all visible observations, but never resend previous
            # private reasoning in the recovery request.
            if self.overruns:
                messages = _visible(messages)
            try:
                response = self.provider.generate(messages, tools=tools, **options)
            except RelayTurnRejected as error:
                if not recoverable or error.total_tokens is None:
                    raise
                self._overrun(key, error.total_tokens, limit)
            except ModelLengthError as error:
                # This marker reproduces either a fresh decision or the final report.
                # No partial content, tool arguments or reasoning are persisted.
                entry = {
                    "key": key,
                    "finish_reason": "length",
                    "tokens": error.total_tokens,
                }
            else:
                value = dict(
                    content=response.content,
                    tool_call=response.tool_call,
                    metadata={
                        "remaining": (response.metadata or {}).get("remaining", [])
                    },
                )
                entry = {"key": key, "value": value}
                if self.token_budget is not None:
                    entry["tokens"] = (response.metadata or {}).get("total_tokens")
        else:
            rejected, entry = next(self.pending, (None, None))
            if rejected is not None:
                if not recoverable or rejected["key"] != key:
                    raise ValueError("input drift during activity replay")
                self._overrun(key, rejected["tokens"], limit)
            if not entry or key != entry["key"]:
                raise ValueError("input drift during activity replay")
            if "finish_reason" in entry:
                if entry["finish_reason"] != "length" or set(entry) - {
                    "relay_overruns"
                } != {
                    "key",
                    "finish_reason",
                    "tokens",
                }:
                    raise ValueError("invalid checkpoint termination marker")
            else:
                response = Response(**entry["value"])
        if self.overruns:
            if self.pending is None:
                entry["relay_overruns"] = self.overruns
            elif entry.get("relay_overruns") != self.overruns:
                raise ValueError("invalid relay overrun replay")
            self.overruns = []
        if self.token_budget is not None:
            tokens = entry.get("tokens")
            if type(tokens) is not int or tokens < 1:
                raise ValueError("activity token protection requires valid usage")
            self.tokens += tokens
        self.calls.append(entry)
        if entry.get("finish_reason") == "length":
            raise ModelLengthError(entry["tokens"])
        return response

    def finish(self):
        if self.overruns:
            raise ValueError("unresolved relay overrun")
        if self.pending is not None:
            if next(self.pending, None) is not None:
                raise ValueError("unused model decision during replay")
            self.reused += 1
        row = dict(
            trace=self.trace,
            calls=self.calls,
            digest=fingerprint([self.trace, self.calls]),
        )
        self.log.write(encode(row) + "\n")
        self.log.flush()
