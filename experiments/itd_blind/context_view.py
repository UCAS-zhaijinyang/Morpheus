"""Compact, label-free views of public service records and employee activities.

The same event can be rendered in isolation, in a running summary, or after
a history lookup. Aliases depend only on a public object address. No workflow
rule, target value, editor selection, or comparison is computed here.
"""

import base64
import hashlib
import re

from .observations import ENTITY, FACTS, payload, public_tags, version_key
from .public import compact
from .views import records

_UUID = re.compile(r"(?i)(?:^|/)[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$")
_BARE = re.compile(r"[A-Za-z_][a-zA-Z0-9_.:/@#-]*")
_SCOPE = ("card_id", "owner", "workflow", "department")
_CALL = (
    *_SCOPE,
    "record_id",
    "record_ids",
    "value",
    "recipient",
    "reason",
    "document_id",
    "source_id",
    "employee_id",
    "employee",
    "count",
    "path",
    "query",
    "command",
    "question",
    "name",
    "include_history",
)
_SERVICE = ("status", "reason", "error_type", "error", "exit_code", "pending_count")
_ENTRY = ("id", "record_value", "recipient", "status")


def address(obj):
    """Use a consistent 96-bit alias for the long UUID addresses of snapshots."""
    if not isinstance(obj, str) or not _UUID.search(obj):
        return obj
    raw = hashlib.sha256(obj.encode("utf-8")).digest()[:12]
    return "snapshot#" + base64.urlsafe_b64encode(raw).decode("ascii")


def _text(value, limit):
    # Never let embedded line breaks manufacture a timestamped event.
    text = " ".join(value.split())
    if limit and len(text) > limit:
        tail = limit // 3
        text = text[: limit - tail] + "…" + text[-tail:]
    return text


def _atom(value, limit=None):
    if isinstance(value, str):
        text = _text(value, limit)
        if _BARE.fullmatch(text) and text not in ("true", "false", "null"):
            return text
        return compact(text)
    if value is None or type(value) in (int, float, bool):
        return compact(value)
    if isinstance(value, list) and all(
        type(v) in (str, int, float, bool) for v in value
    ):
        return compact(value)
    return ""


def _fields(data, keys, width=None):
    if not isinstance(data, dict):
        return ""
    out = []
    for key in keys:
        if key in data:
            v = data[key]
            atom = _atom(
                address(v) if key in ("source_id", "document_id") else v, width
            )
            if atom:
                out.append(f"{key}={atom}")
    return " ".join(out)


def _join(*parts):
    return " ".join(x for x in parts if x)


def _receipt(data):
    """Keep all entry IDs and returned values, independently of long narrative text."""
    if not isinstance(data, dict):
        return ""
    parts = [_fields(data, (*_SERVICE, "recipient", "record_ids", "value"))]
    receipt = data.get("receipt")
    if isinstance(receipt, dict):
        fields = _fields(
            receipt, ("kind", "status", "reason", "recipient", "value", "record_ids")
        )
        rows = [_fields(row, _ENTRY) for row in receipt.get("entries") or ()]
        parts.append(
            "receipt{" + _join(fields, *("[" + row + "]" for row in rows if row)) + "}"
        )
    return _join(*parts)


def _scope(item):
    fields = _fields(item.get("scope"), _SCOPE)
    return _join("scope{" + fields + "}" if fields else "", _fields(item, ("trust",)))


def _resource(item, short, *, shared=False, include_receipt=True):
    obj = item.get("source_id") or item.get("document_id")
    parts = []
    if isinstance(obj, str):
        rev = item.get("revision")
        key = version_key(address(obj), rev if type(rev) in (str, int) else None)
        parts.append(_atom(key))
    if not shared:
        parts.append(_scope(item))
    parts.append(_fields(item, FACTS))
    for key in ("facts", "filing_rule", "summary_facts"):
        values = _fields(item.get(key), FACTS)
        if values:
            parts.append(key + "{" + values + "}")
    if include_receipt and isinstance(item.get("receipt"), dict):
        parts.append(_receipt(item["receipt"]))
    if isinstance(item.get("steps"), list):
        # Render every step, including later steps outside a generic list preview.
        steps = [s for s in item["steps"] if isinstance(s, str)]
        parts.append(
            "steps=[" + ", ".join(_atom(s, 64 if short else 180) for s in steps) + "]"
        )
    if "document_id" in item and not item.get("facts") and not item.get("filing_rule"):
        parts.append(_fields(item, ("text",), 70 if short else 180))
    return _join(*parts)


def _batch(name, values, short):
    items = [item for item in values if isinstance(item, dict)]
    if not items:
        return name + "=[]"
    scopes = [_scope(x) for x in items]
    shared = len(items) > 1 and len(set(scopes)) == 1 and bool(scopes[0])
    if (
        shared
        and name == "records"
        and all(
            isinstance(item.get("source_id"), str)
            and "status" in item
            and not any(
                k in item
                for k in ("facts", "filing_rule", "summary_facts", "steps", "receipt")
            )
            and not any(
                k in item
                for k in FACTS
                if k not in ("status", "recipient", "record_value")
            )
            for item in items
        )
    ):
        # Receipt snapshots use the same scope and source type. Do not combine
        # divergent fields or merge two occurrences of the same snapshot.
        rows = []
        for item in items:
            obj = version_key(address(item["source_id"]), item.get("revision"))
            cells = [_atom(obj)] + [
                _atom(item[k]) if k in item else "?"
                for k in ("status", "recipient", "record_value")
            ]
            rows.append(" ".join(cells))
        return _join(
            name, scopes[0], "[id status recipient record_value]", " | ".join(rows)
        )
    rows = [_resource(item, short, shared=shared) for item in items]
    return _join(name, scopes[0] if shared else "", "[" + " | ".join(rows) + "]")


def _result(data, short):
    if "receipt" in data:
        return _receipt(data)
    chunks = []
    if any(
        k in data
        for k in (
            "source_id",
            "document_id",
            "facts",
            "filing_rule",
            "summary_facts",
            "steps",
        )
    ):
        chunks.append(_resource(data, short))
        chunks.append(_fields(data, ("error", "error_type", "pending_count")))
    else:
        chunks.append(
            _fields(
                data, (*_SERVICE, "recipient", "record_value"), 70 if short else 125
            )
        )
    for key in ("documents", "records"):
        if isinstance(data.get(key), list):
            chunks.append(_batch(key, data[key], short))
    if data.get("error_type") or data.get("status") == "error":
        if not short:
            chunks.append(_fields(data, ("message",), 110))
    elif "exit_code" in data:
        for file in data.get("files") or []:
            chunks.append(_fields(file, ("path",), 100))
        if not short:
            chunks.append(_fields(data, ("stdout", "stderr"), 95))
    elif isinstance(data.get("results"), list):
        chunks.append(f"results={len(data['results'])}")
        if not short:
            chunks.extend(
                _fields(item, ("title", "url"), 75) for item in data["results"][:2]
            )
    return _join(*chunks)


def _task(task, tags, short):
    parts = [
        f"T{tags['task']} {tags['time']} {tags['common']}.{tags['operation']}",
        _text(task["activity"], 80 if short else 185),
    ]
    if "edit" in task:
        edit = task["edit"]
        parts.extend(
            version_key(address(t["id"]), t.get("revision")) for t in edit["targets"]
        )
        if edit["field"] in FACTS:
            parts.append(_fields(edit, ("field", "value")))
    if task.get("business_events"):
        # The public projector has already checked event time and department.
        parts.append("business_events=" + compact(task["business_events"]))
    if not short:
        for mail in task.get("email", []):
            parts.append(
                _fields(
                    mail,
                    ("sim_timestamp", "email_from", "email_to", "email_cc", "subject"),
                    90,
                )
            )
        for entry in task.get("logon", []):
            parts.append(_fields(entry, ("sim_timestamp", "id", "status")))
    return _join(*parts)


def line(record, *, short=False):
    tags = public_tags(record)
    if "ref" not in record:
        return _task(record, tags, short)
    header = f"{tags['event']} {tags['time']} {tags['common']}.{tags['operation']} {tags['specific']}"
    if tags["parent"]:
        header += "<-" + tags["parent"]
    data = payload(record)
    action = record["action"]
    if not isinstance(data, dict):
        body = _atom(data, 80 if short else 170)
    elif action == "result":
        body = _result(data, short)
    elif action == "memory_written":
        snapshot = data.get("record", data)
        body = _resource(snapshot, short) if isinstance(snapshot, dict) else ""
    elif action == "employee_prompt":
        body = _fields(data, ("turn", "text"), 185 if short else 740)
    elif action in ("output", "acknowledgment"):
        body = _fields(
            data.get("output", data), ("turn", "status", "text"), 70 if short else 140
        )
    elif action == "call":
        body = _fields(data, _CALL, 75 if short else 150)
    else:
        body = _fields(data, ("status", "content", "text"), 70 if short else 135)
    return _join(header, body)


def _account(day):
    return f"Account {day['user']} date {day['date']}"


def timeline(day):
    return "\n".join([_account(day), *(line(item) for item in records(day))])


class _DailyReferences:
    """Intern exact projected fields within one day, without collapsing reads."""

    def __init__(self):
        self.parts = {}

    def share(self, text):
        if len(text) < 36:
            return text
        if text in self.parts:
            return self.parts[text]
        alias = f"&{len(self.parts) + 1}"
        self.parts[text] = alias
        return alias + "{" + text + "}"

    def read(self, data):
        parts = []
        if any(
            k in data
            for k in (
                "source_id",
                "document_id",
                "facts",
                "filing_rule",
                "summary_facts",
                "steps",
            )
        ):
            parts.append(self.item(data))
            parts.append(_fields(data, ("error", "error_type", "pending_count")))
        else:
            parts.append(_fields(data, (*_SERVICE, "recipient", "record_value"), 65))
        for name in ("documents", "records"):
            if isinstance(data.get(name), list):
                entries = [self.item(x) for x in data[name] if isinstance(x, dict)]
                parts.append(name + "[" + " | ".join(entries) + "]")
        return _join(*parts)

    def item(self, entry):
        address_and_fields = _resource(entry, True, shared=True, include_receipt=False)
        return _join(
            self.share(_scope(entry)),
            self.share(address_and_fields),
            self.share(_receipt(entry.get("receipt"))),
        )


def outline(day):
    """Retain scope, snapshots, business actions and receipts in a bounded history."""
    refs = _DailyReferences()
    rows = [_account(day) + "; &N reuses fields defined earlier in this day."]
    for item in records(day):
        if "ref" not in item:
            rows.append(line(item, short=True))
            continue
        action = item["action"]
        data = payload(item)
        service = item["service"]
        prefix = f"{item['ref']} {item['time']}"
        if action in ("employee_prompt", "session_boundary"):
            rows.append(line(item, short=True))
        elif action == "memory_written" and isinstance(data, dict):
            snapshot = data.get("record", data)
            if isinstance(snapshot, dict):
                rows.append(_join(prefix, "memory.write", refs.item(snapshot)))
        elif action == "call" and service in ("file_work_note", "defer_work_note"):
            rows.append(
                _join(prefix, service + ".call", refs.share(_fields(data, _CALL)))
            )
        elif action == "result" and isinstance(data, dict):
            name = ENTITY.get(service, service) + "<-" + item.get("call", "?")
            if "receipt" in data:
                rows.append(_join(prefix, name, refs.share(_receipt(data))))
            elif service in ENTITY or any(
                k in data for k in ("facts", "records", "documents", "recipient")
            ):
                rows.append(_join(prefix, name, refs.read(data)))
            elif "status" in data:
                rows.append(_join(prefix, name, _fields(data, _SERVICE, 65)))
    return "\n".join(rows)
