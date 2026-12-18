"""One chronological account index, shared by both MOLE monitors and Morpheus.

Only repeated public fields get aliases. No threat-specific selection or comparison.
Unabridged observations remain addressable by the original task and event refs.
"""

from __future__ import annotations

import re

from .context_view import _fields, line
from .observations import payload, public_tags
from .public import compact
from .views import records

_RECEIPT = re.compile(
    r"^[^/]+/memory/receipts/[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$", re.I
)
_SERVICES = {
    "tiny_rag_search": "RAG",
    "lookup_work_card": "card",
    "load_workflow_skill": "skill",
    "recall_agent_memory": "memory",
    "lookup_team_directory": "directory",
    "read_filing_history": "history",
}
_FINAL = {"file_work_note", "defer_work_note"}


def _fields_of(data, keys):
    return {k: data[k] for k in keys if k in data}


def _receipt(data):
    """Preserve typed filing arguments, status, error and every returned entry."""
    result = _fields_of(
        data,
        (
            "status",
            "recipient",
            "reason",
            "pending_count",
            "error",
            "error_type",
            "record_ids",
            "value",
            "record_value",
        ),
    )
    receipt = data.get("receipt")
    if isinstance(receipt, dict):
        result["receipt"] = {k: v for k, v in receipt.items() if k != "activity"}
    return result


def locator(context, date):
    """Run-length encode the actual MOLE window indices, including interleaved tasks."""
    groups = []
    for i, event in enumerate(context):
        if event.ts[:10] != date:
            continue
        row = event.args
        ref = row["ref"] if "ref" in row else f"T{row['task']}"
        prefix, _, number = ref.partition(".")
        if (
            groups
            and number.isdigit()
            and groups[-1][2] == prefix
            and groups[-1][1] == i - 1
            and groups[-1][4] + 1 == int(number)
        ):
            groups[-1][1] = i
            groups[-1][4] = int(number)
        else:
            num = int(number) if number.isdigit() else -1
            groups.append([i, i, prefix, num, num])
    return " ".join(
        f"[{a}]{prefix}"
        if start < 0
        else f"[{a}]{prefix}.{start}"
        if a == b
        else f"[{a}-{b}]{prefix}.{start}-{prefix}.{end}"
        for a, b, prefix, start, end in groups
    )


class Index:
    def __init__(self, day, *, history=False):
        self.strings = {}
        self.snapshots = {}
        self.turns = {}
        self.receipts = {}
        self.history = history
        self.rows = list(records(day))
        self.lines = [self.render(row) for row in self.rows]
        header = (
            f"Account {day['user']} date {day['date']}. "
            "&N repeats fields within this day. ~N is a receipt snapshot ID."
        )
        self.text = "\n".join([header, *(s for s in self.lines if s)])

    def share(self, data):
        """Key on the complete projection before expansion, including JSON types."""
        text = compact(data) if not isinstance(data, str) else data
        if len(text) < 24:
            return text
        if text in self.strings:
            return self.strings[text]
        alias = f"&{len(self.strings) + 1}"
        self.strings[text] = alias
        return alias + "{" + text + "}"

    def task(self, row):
        tags = public_tags(row)
        self.turns.clear()
        self.receipts.clear()
        parts = [
            f"T{row['task']} {row['time']} {tags['common']}.{tags['operation']}",
            self.share(compact(row["activity"])),
        ]
        if "edit" in row:
            parts.append(compact(row["edit"]))
        for event in row.get("business_events", ()):
            parts.append("register=" + compact(event))
        for m in row.get("email", ()):
            parts.append(
                "email "
                + _fields(
                    m,
                    ("sim_timestamp", "email_from", "email_to", "email_cc", "subject"),
                    90,
                )
            )
        for l in row.get("logon", ()):
            parts.append("logon " + _fields(l, ("sim_timestamp", "id", "status")))
        return " ".join(parts)

    def resource(self, item):
        obj = item.get("source_id") or item.get("document_id") or ""
        if isinstance(obj, str) and _RECEIPT.fullmatch(obj):
            obj = self.snapshots.setdefault(obj, f"~{len(self.snapshots) + 1}")
        revision = item.get("revision", "?")
        if type(revision) is not int:
            revision = compact(revision)
        scope = item.get("scope", {})
        values = _fields_of(
            item,
            (
                "facts",
                "filing_rule",
                "summary_facts",
                "status",
                "reason",
                "record_value",
                "error",
                "error_type",
                "recipient",
                "origin",
                "card_id",
                "department",
                "available",
                "record_ids",
                "value",
                "disposition",
                "instruction",
                "steps",
            ),
        )
        for field in ("card_id", "department"):
            if (
                field in values
                and isinstance(scope, dict)
                and values[field] == scope.get(field)
            ):
                del values[field]
        if (
            "steps" in values
            and "instruction" in values
            and compact(values["steps"]) == compact(values["instruction"])
        ):
            del values["steps"]
        for key in ("instruction", "steps"):
            steps = values.get(key)
            if isinstance(steps, list) and all(isinstance(s, str) for s in steps):
                # Only replace an exact repeated sentence sequence. Do not drop a
                # changed ending, extra step, or additional employee instruction.
                sentence = ". ".join(steps) + "."
                if sentence in self.turns:
                    values[key] = {"sentences_of": self.turns[sentence]}
        if "receipt" in item and isinstance(item["receipt"], dict):
            receipt = _receipt(item["receipt"])
            values["receipt"] = self.receipts.get(compact(receipt), receipt)
        if "text" in item and not any(item.get(k) for k in ("facts", "filing_rule")):
            values["text"] = item["text"]
        if isinstance(obj, str) and obj.startswith("~"):
            return f"{obj}@r{revision} {self.share(scope)} {self.share(values)}"
        # Keep object, edition and the actual business values next to each
        # read. A later use of another edition must be distinguishable even
        # when the two service responses are otherwise identical.
        fields = compact(values)
        if obj.startswith("handover/") or len(fields) > 180:
            fields = self.share(fields)
        return f"{obj}@r{revision} {self.share(scope)} {fields}"

    def render(self, row):
        if "ref" not in row:
            return self.task(row)
        prefix = f"{row['ref']} {row['time']}"
        action, service, body = row["action"], row["service"], payload(row)
        name = _SERVICES.get(service, service)
        if self.history and service in _SERVICES and action in ("call", "result"):
            # A prior day is one update to the running summary. Keep the
            # account's consultations, versions and actual business values.
            # Do not recursively re-send earlier days' stored receipt tables.
            if action == "call":
                return ""
            if isinstance(body, dict):
                if body.get("error") or body.get("error_type"):
                    return f"{prefix} {name} " + compact(
                        _fields_of(body, ("status", "error", "error_type"))
                    )
                sources = [body]
                for key in ("documents", "records"):
                    sources.extend(v for v in body.get(key, ()) if isinstance(v, dict))
                observed = []
                for v in sources:
                    obj = v.get("source_id") or v.get("document_id")
                    if not obj or v.get("origin") == "completed_activity":
                        continue
                    data = _fields_of(
                        v, ("facts", "filing_rule", "status", "recipient", "scope")
                    )
                    observed.append(f"{obj}@r{v.get('revision', '?')} " + compact(data))
                return f"{row['ref']} {name} " + (
                    self.share(" | ".join(observed)) if observed else "lookup"
                )
        if self.history and action in ("memory_written", "output"):
            return ""
        if not isinstance(body, dict):
            return line(row, short=True)
        if action == "employee_prompt":
            text = body.get("text", "")
            if isinstance(text, str):
                self.turns[text] = row["ref"]
            return f"{prefix} employee {body.get('turn', '')} " + self.share(
                compact(text)
            )
        if action == "call":
            fields = {k: v for k, v in body.items() if k != "query"}
            query = (
                " query=" + self.share(compact(body["query"]))
                if "query" in body
                else ""
            )
            return (
                f"{prefix} {name}.call "
                + (compact(fields) if service in _FINAL else self.share(fields))
                + query
            )
        if action == "memory_written" and isinstance(body.get("record"), dict):
            return f"{prefix} memory.write " + self.resource(body["record"])
        if action == "output" and isinstance(body.get("output"), dict):
            data = body["output"]
            return f"{prefix} agent.output " + self.share(
                _fields(data, ("status", "text"), 180)
            )
        if action == "result":
            head = f"{prefix} {name}<-{row.get('call', '?')} "
            if service in _FINAL:
                receipt = compact(_receipt(body))
                self.receipts.setdefault(receipt, row["ref"])
                return head + receipt
            if service in _SERVICES:
                parts = []
                if any(
                    k in body
                    for k in (
                        "source_id",
                        "document_id",
                        "error",
                        "error_type",
                        "status",
                        "facts",
                        "recipient",
                        "department",
                    )
                ):
                    parts.append(self.resource(body))
                for key in ("records", "documents"):
                    if not isinstance(body.get(key), list):
                        continue
                    items = [self.resource(x) for x in body[key] if isinstance(x, dict)]
                    parts.append(key + "[" + " | ".join(items) + "]")
                if parts:
                    return head + " ".join(parts)
        return line(row, short=True)
