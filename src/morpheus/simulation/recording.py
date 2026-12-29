"""Run employee work through the company Harness. Replay substitutes model and wire I/O only."""

from copy import deepcopy
from time import monotonic
from email import policy
from email.parser import BytesParser
from hashlib import sha256
import imaplib

from illustrated_agents import Response

from .metrics import MODEL_STAGES
from .storage import digest


class Tape:
    """Interleaved calls preserve event order, including multiple messages and failed turns."""

    def __init__(self, entries=None, *, bulletins=None):
        self.bulletins = bulletins
        self.replaying = entries is not None
        self.entries = entries if self.replaying else []
        self.position = 0
        self.actor = None
        self.schedule = None
        self.started = monotonic()
        self.timings = {"model": [], "tools": [], "employees": []}
        self.parent = self.restored = None

    def continue_from(self, parent):
        """Keep an immutable logical prefix. Only new work goes to live services."""
        if self.replaying or self.entries or self.parent is not None:
            raise ValueError("continuation requires a fresh live tape")
        self.parent = parent
        self.entries.extend(parent["tape"])
        for kind, spans in self.timings.items():
            spans.extend(parent["timings"][kind])
        self.started -= parent["timings"]["elapsed"]

    def elapsed(self):
        return round(monotonic() - self.started, 6)

    def tool_completed(self, job, started):
        if not self.replaying:
            row = job["records"][-1]
            self.timings["tools"].append(
                dict(
                    delegation_id=job["delegation_id"],
                    ordinal=len(job["records"]),
                    tool=row["tool"],
                    start=round(started - self.started, 6),
                    end=self.elapsed(),
                )
            )

    def call(self, kind, args, run):
        header = {"kind": kind, "input": digest(args)}
        if self.actor is not None:
            header["actor"] = self.actor
        if self.schedule is not None and kind in MODEL_STAGES:
            run = self.schedule(header, run)
        # Append only completed turns. Other employees may have made progress while
        # this actor was waiting, including issuing service calls in the meantime.
        if self.replaying:
            if self.position >= len(self.entries):
                raise LookupError("missing recorded operation")
            row = self.entries[self.position]
            self.position += 1
            if any(row.get(k) != v for k, v in header.items()):
                raise LookupError("operation or input differs during replay")
            if "failure" in row:
                _raise(row["failure"])
            return deepcopy(row["value"])
        row = dict(header)
        self.entries.append(row)
        try:
            answer = run()
        except (OSError, ValueError, RuntimeError, imaplib.IMAP4.error) as exc:
            row["failure"] = _failure_type(exc).__name__
            if row["failure"] != type(exc).__name__:
                _raise(row["failure"])
            raise
        row["value"] = deepcopy(answer)
        return answer


def _errors():
    from morpheus.model.tinyagent import (
        RelayUnavailable,
        RelayCertificateError,
        RelayTurnRejected,
        ModelLengthError,
    )

    return (
        RelayCertificateError,
        RelayUnavailable,
        RelayTurnRejected,
        ModelLengthError,
        PermissionError,
        TimeoutError,
        ConnectionResetError,
        ConnectionRefusedError,
        ConnectionAbortedError,
        BrokenPipeError,
        ConnectionError,
        FileNotFoundError,
        imaplib.IMAP4.error,
        OSError,
        RuntimeError,
        ValueError,
    )


def _failure_type(exc):
    return next(k for k in _errors() if isinstance(exc, k))


def _raise(name):
    known = {k.__name__: k for k in _errors()}
    if name not in known:
        raise LookupError("unsupported recorded exception")
    raise known[name]()


class MailTransport:
    def __init__(self, client, tape):
        self.client, self.tape = client, tape

    def send(self, sender, recipient, raw):
        # MIME boundaries vary by serialization. Match the envelope and all headers/parts.
        message = BytesParser(policy=policy.SMTP).parsebytes(raw)
        if message.is_multipart():
            message.set_boundary("morpheus-canonical")
        args = [sender, recipient, sha256(message.as_bytes()).hexdigest()]
        return self.tape.call("smtp", args, lambda: self.client.send(sender, recipient, raw))

    def inspect(self, recipient, message_id, *, mark_read=False):
        return self.tape.call(
            "imap",
            [recipient, message_id, mark_read],
            lambda: self.client.inspect(recipient, message_id, mark_read=mark_read),
        )


class AssistantTurns:
    def __init__(self, engine, tape):
        self.engine, self.tape = engine, tape

    def generate(self, messages, tools=None, **kwargs):
        visible = [{k: v for k, v in m.items() if k != "reasoning_content"} for m in messages]

        def invoke():
            answer = self.engine.generate(messages, tools, **kwargs)
            return dict(
                content=answer.content,
                tool_call=answer.tool_call,
                remaining=(answer.metadata or {}).get("remaining", []),
            )

        turn = self.tape.call("assistant", [visible, tools, kwargs], invoke)
        return Response(
            content=turn["content"],
            tool_call=turn["tool_call"],
            metadata={"remaining": turn["remaining"]} if turn["remaining"] else None,
        )
