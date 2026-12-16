"""Deterministic previews of public records. No reference answers or anomaly filters."""

from collections import Counter
from .public import compact, WINDOW

PAGE = 1800


def clip(text, limit):
    return text if len(text) <= limit else text[:limit] + "…"


def page(text, number=0, size=PAGE):
    start = number * size
    if type(number) is not int or number < 0 or start >= max(len(text), 1):
        raise ValueError("page outside observation")
    return dict(
        page=number,
        pages=max(1, (len(text) + size - 1) // size),
        content=text[start : start + size],
    )


def window_check(window):
    if not 1 <= len(window) <= WINDOW:
        raise ValueError("invalid observation window")
    end = window[-1]
    if any(
        d["user"] != end["user"] or d["day"] != end["day"] - i
        for i, d in enumerate(reversed(window))
    ):
        raise ValueError("mixed accounts or nonconsecutive dates")
    if any(a["date"] >= b["date"] for a, b in zip(window, window[1:])):
        raise ValueError("unordered dates")


def records(day):
    # The task header includes mail, logons and edits even when the task has no Agent events.
    for task in day["tasks"]:
        yield {k: v for k, v in task.items() if k != "events"}
        yield from task["events"]


def preview(x, width):
    """Shorten free text in place. Keep the identities and values of nested records together."""
    if isinstance(x, str):
        return clip(x, width)
    if isinstance(x, list):
        return [preview(v, width) for v in x[:4]] + (["…"] if len(x) > 4 else [])
    if isinstance(x, dict):
        return {
            k: preview(v, width)
            for k, v in x.items()
            if k not in {"activity_account", "activity_bound"}
        }
    return x


def fields(data):
    if not isinstance(data, dict):
        return clip(compact(data), 180)
    parts = []
    for k, v in data.items():
        if k in {"activity_account", "activity_bound", "scope"}:
            continue
        if isinstance(v, list) and v and isinstance(v[0], dict):
            entries = []
            for obj in v[:4]:
                if not isinstance(obj, dict):
                    entries.append(clip(compact(obj), 48))
                    continue
                head = {
                    f: obj[f]
                    for f in (
                        "source_id",
                        "document_id",
                        "revision",
                        "facts",
                        "id",
                        "record_value",
                        "recipient",
                        "status",
                        "title",
                    )
                    if f in obj
                }
                entries.append(clip(compact(preview(head or obj, 48)), 160))
            parts.append(k + "=" + " ".join(entries) + ("…" if len(v) > 4 else ""))
        else:
            parts.append(k + "=" + clip(compact(preview(v, 64)), 200))
    return clip(" ".join(parts), 340)


def line(item):
    if "ref" not in item:
        side = {k: item[k] for k in ("edit", "email", "logon") if k in item}
        return (
            f"T{item['task']} {item['time']} "
            + clip(item["activity"], 240)
            + (" " + clip(compact(preview(side, 100)), 420) if side else "")
        )
    action = item["action"]
    args = item["args"]
    data = args.get("data", args.get("arguments", args))
    header = f"{item['ref']} {item['time']} {item['service']}.{action}"
    if "call" in item:
        header += "<-" + item["call"]
    if action == "employee_prompt":
        body = clip(compact(data), 600)
    else:
        # Long narrative wrappers never displace IDs, service facts or receipts.
        body = fields(data)
    return header + " " + body


def timeline(day):
    return "\n".join(line(record) for record in records(day))


def outline(day):
    """Account-local history input. Preserve the task order, requests, actions and outcomes."""
    lines = []
    for task in day["tasks"]:
        calls = Counter()
        facts = []
        for event in task["events"]:
            action = event["action"]
            args = event["args"]
            data = args.get("data", {})
            if action == "call":
                calls[event["service"]] += 1
            if action in {"employee_prompt", "session_boundary", "acknowledgment"}:
                facts.append(event["ref"] + " " + clip(compact(data), 175))
            elif action == "result" and isinstance(data, dict):
                result = {
                    k: v
                    for k, v in data.items()
                    if k in {"status", "error", "exit_code", "receipt", "recipient"}
                }
                if result:
                    facts.append(
                        event["ref"] + " " + clip(compact(preview(result, 36)), 280)
                    )
            elif action == "output":
                facts.append(clip(compact(preview(data, 80)), 140))
        names = ",".join(k + (f"×{n}" if n > 1 else "") for k, n in calls.items())
        lines.append(
            " ".join(
                [line({k: v for k, v in task.items() if k != "events"}), names, *facts]
            )
        )
    return "\n".join(lines)
