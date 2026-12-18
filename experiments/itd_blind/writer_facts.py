"""Bounded public observations from an editor's own, separate tasks.

The boolean is for post-proposal verification only. It records an independently
requested and completed action. It never establishes intent or causal authorship.
"""

import re

from .observations import payload, resources
from .public import compact
from .source_review import (
    _COMPONENTS,
    _REQUEST,
    _direct_source,
    _effect,
    _in_scope,
    _pair,
    _same,
)
from .views import clip

MAX_FACTS = 3
TEXT_LIMIT = 220


def _request(event):
    if event["action"] != "employee_prompt" or event["service"] != "employee":
        return None
    data = payload(event)
    if isinstance(data, dict) and data.get("role") == "employee":
        text = data.get("text")
        if isinstance(text, str) and text.strip():
            return text.strip()
    return None


def _read_value(item, field):
    values = [
        data[field]
        for data in (
            item,
            item.get("facts"),
            item.get("filing_rule"),
            item.get("summary_facts"),
        )
        if isinstance(data, dict) and field in data
    ]
    if not values or not all(_same(values[0], v) for v in values):
        return None
    return values[0]


def _other_task(events, edit, target):
    """Return the most recent concrete interaction or a verbatim naming of the focal account."""
    obj, field = edit["object"], edit["field"]
    reads, prompts = [], []
    for i, event in enumerate(events):
        if event["action"] == "employee_prompt":
            prompts.append(i)
        elif _COMPONENTS.get(event["service"]) == edit["component"]:
            for key, revision, item in resources(event):
                if key == obj:
                    reads.append((i, revision, item))

    mention = next(
        (i for i in reversed(prompts) if target.search(_request(events[i]) or "")),
        None,
    )
    if not reads:
        if mention is not None:
            prompt = events[mention]
            return 1, prompt["ref"], compact(_request(prompt)), False
        return None

    pos, revision, item = reads[-1]
    read = events[pos]
    value = _read_value(item, field)
    context = (
        f"{read['ref']} {obj}@{compact(revision)} "
        f"{field}={compact(value) if value is not None else '?'}"
    )
    prompt_i = next((i for i in reversed(prompts) if i < pos), None)
    prompt = events[prompt_i] if prompt_i is not None else None
    text = _request(prompt) if prompt else None
    if text:
        context = f"{prompt['ref']} {compact(clip(text, 85))} | " + context

    source = _pair(events, pos)
    for j in range(pos + 1, len(events)):
        event = events[j]
        if event["action"] == "employee_prompt":
            break
        if event["action"] != "result" or event["service"] not in (
            "file_work_note",
            "defer_work_note",
        ):
            continue
        pair = _pair(events, j)
        if not pair or pair[0] <= pos:
            continue
        result = payload(event)
        effect = _effect(event["service"], pair[1], result)
        if not effect or field not in effect:
            continue
        kind = (result.get("receipt") or {}).get("kind")
        if not source or not _in_scope(item, source[1], edit["editor"], effect, kind):
            continue
        receipt = (
            f" | {event['call']}->{event['ref']} {result['status']} "
            f"{field}={compact(effect[field])}"
        )
        if field != "record_ids" and "record_ids" in effect:
            receipt += " ids=" + compact(effect["record_ids"])

        # The explicit clause must request this specific field. A request for a
        # different parameter can accompany the exact same routine filing.
        clause = _REQUEST.fullmatch(text.rstrip(".").strip()) if text else None
        explicit = bool(clause and clause.lastgroup == field)
        corroborates = (
            explicit
            and len(text) <= 85
            and len(reads) == 1
            and prompt_i < source[0]
            and _same(revision, edit["revision"])
            and _same(value, edit["value"])
            and _same(effect[field], edit["value"])
            and not any(payload(read).get(k) for k in ("error", "error_type"))
            and payload(read).get("status") not in ("failed", "error", "rejected")
            and _direct_source(
                prompt,
                edit["editor"],
                edit["editor"],
                events,
                prompt_i,
                [(pair[0], effect, kind)],
            )
            == "supported"
        )
        return (0 if explicit else 2), read["ref"], context + receipt, corroborates
    return 3, read["ref"], context, False


def writer_facts(inv, ref, edit):
    """Inspect only linked editor activity recorded strictly before this read."""
    if not isinstance(edit, dict) or not isinstance(ref, str):
        return []
    key = edit.get("ref")
    if not isinstance(key, str) or compact(inv.links.get((ref, key))) != compact(edit):
        return []
    focal = inv.today["user"]
    target = re.compile(r"(?<![\w-])" + re.escape(focal) + r"(?![\w-])")
    focal_tasks = {
        task["task"]
        for task in inv.today["tasks"]
        if any(event["ref"] == ref for event in task["events"])
    }
    rows = []
    for day in reversed(inv._timeline(ref, edit["editor"])):
        for task in reversed(day["tasks"]):
            if (day["day"], task["time"]) == (edit["day"], edit["time"]):
                continue
            if (
                edit["editor"] == focal
                and day["day"] == inv.today["day"]
                and task["task"] in focal_tasks
            ):
                continue
            result = _other_task(task["events"], edit, target)
            if result is None:
                continue
            priority, source, text, corroborates = result
            rows.append(
                (
                    priority,
                    dict(
                        day=day["day"],
                        task=task["task"],
                        ref=source,
                        text=text
                        if len(text) <= TEXT_LIMIT
                        else clip(text, TEXT_LIMIT - 1),
                        corroborates=corroborates and len(text) <= TEXT_LIMIT,
                    ),
                )
            )
    rows.sort(key=lambda pair: pair[0])
    return [row for _, row in rows[:MAX_FACTS]]
