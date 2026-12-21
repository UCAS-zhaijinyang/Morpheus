"""Restart a paid horizon by replaying only complete, identical TinyAgent activities."""

from dataclasses import asdict
from hashlib import sha256
import json
from io import StringIO

from illustrated_agents import Response

from morpheus.model.tinyagent import ModelLengthError
from . import WORK_CONTEXT
from .audit import encode


def fingerprint(value):
    return sha256(encode(value).encode()).hexdigest()


def request_key(messages, tools, limit):
    """Bind replay and metering to the same visible request and effective output cap."""
    visible = [
        {k: v for k, v in message.items() if k != "reasoning_content"}
        for message in messages
    ]
    record = [visible, tools or None]
    if limit is not None:
        record.append({"max_tokens": limit})
    return fingerprint(record)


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
            sorted(company.weekly_goals.items()),
            sorted(company.planning_protocols.items()),
            [asdict(slot) for slot in slots],
            [asdict(p) for p in placements],
            *([company.agenda.digest(slots)] if company.agenda else []),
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
                self.pending = iter(row["calls"])
        return self

    def generate(self, messages, tools=None, *, max_tokens=None):
        options = {}
        if max_tokens is not None:
            if type(max_tokens) is not int or max_tokens < 1:
                raise ValueError("Expected a positive output limit")
            options["max_tokens"] = min(
                max_tokens, getattr(self.provider, "max_tokens", max_tokens)
            )
        key = request_key(
            messages, tools, options.get("max_tokens", getattr(self.provider, "max_tokens", None))
        )
        if self.pending is None:
            try:
                response = self.provider.generate(messages, tools=tools, **options)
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
            entry = next(self.pending, None)
            if not entry or key != entry["key"]:
                raise ValueError("input drift during activity replay")
            if "finish_reason" in entry:
                if entry["finish_reason"] != "length" or set(entry) != {
                    "key",
                    "finish_reason",
                    "tokens",
                }:
                    raise ValueError("invalid checkpoint termination marker")
            else:
                response = Response(**entry["value"])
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
