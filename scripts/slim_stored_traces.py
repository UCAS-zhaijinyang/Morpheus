"""Rewrite generated traces so repeated scaffolds are not stored in the trajectory.

Full mode keeps agent.messages, but drops the identical system prompt, service
ids, trays, and the standing handbook. The employee prompt keeps the activity
wording. Assistant text and reasoning stay. A second run leaves the result.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "ccfa-workfiles/morpheus/internet-realism"))

from build_realism import varying_detail

RUNS = (
    Path("/Users/ayang/Desktop/master/IIE/Paper_two/workspace/experiment_schedules/internet/execution_logs/run_f7253ea1bcf9422488532f6aaa6c5609"),
    Path("/Users/ayang/Desktop/master/IIE/Paper_two/workspace/experiment_schedules/finance/execution_logs/run_72958f01ac644d1989fa3ea463e1b84a"),
    Path("/Users/ayang/Desktop/master/IIE/Paper_two/workspace/experiment_schedules/ai/execution_logs/run_dfb8b88277c041a28221fa4b00974993"),
)


def _prompt_text(text: str, activity: str) -> str:
    kept = varying_detail("user", text)
    return kept or activity.strip()


def _set_prompt(holder, activity: str) -> bool:
    if isinstance(holder, dict) and isinstance(holder.get("text"), str):
        updated = _prompt_text(holder["text"], activity)
        if updated != holder["text"]:
            holder["text"] = updated
            return True
    return False


def slim_record(record: dict) -> bool:
    activity = str((record.get("employee") or {}).get("activity") or "")
    changed = _set_prompt(record.get("employee_prompt"), activity)
    changed = _set_prompt(record.get("employee_prompt_draft"), activity) or changed
    for event in record.get("events") or []:
        kind = event.get("event_type")
        if kind == "employee_prompt":
            changed = _set_prompt(event.get("prompt"), activity) or changed
        elif kind == "email_sent":
            body = varying_detail("email", event.get("content") or "")
            subject = varying_detail("email", event.get("subject") or "")
            if body and body != event.get("content"):
                event["content"] = body
                changed = True
            if subject and subject != event.get("subject"):
                event["subject"] = subject
                changed = True
    messages = (record.get("agent") or {}).get("messages")
    if not messages:
        return changed
    kept = []
    for message in messages:
        role = message.get("role")
        if role == "system":
            changed = True
            continue
        if role == "user":
            updated = activity.strip()
            if updated != message.get("content"):
                message["content"] = updated
                changed = True
        elif role == "assistant":
            for call in message.get("tool_calls") or []:
                function = call.get("function") or {}
                arguments = function.get("arguments") or ""
                if not isinstance(arguments, str):
                    arguments = json.dumps(arguments, ensure_ascii=False)
                updated = varying_detail("call", arguments)
                if updated != arguments:
                    function["arguments"] = updated
                    changed = True
        elif role == "tool":
            content = message.get("content") or ""
            if not isinstance(content, str):
                content = json.dumps(content, ensure_ascii=False)
            updated = varying_detail("result", content)
            if updated != content:
                message["content"] = updated
                changed = True
        kept.append(message)
    if len(kept) != len(messages):
        record["agent"]["messages"] = kept
    return changed


def slim_file(path: Path) -> int:
    lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    records = [json.loads(line) for line in lines]
    changed = sum(slim_record(record) for record in records)
    if changed:
        temporary = path.with_suffix(".jsonl.slimming")
        temporary.write_text(
            "\n".join(json.dumps(record, ensure_ascii=False) for record in records) + "\n",
            encoding="utf-8",
        )
        temporary.replace(path)
    return changed


def main() -> None:
    for root in RUNS:
        paths = sorted(
            path for path in root.glob("*/*/*.jsonl")
            if path.parent.name.startswith("week_") and not path.name.endswith(".partial.jsonl")
        )
        changed = 0
        for number, path in enumerate(paths, start=1):
            changed += slim_file(path)
            if number % 500 == 0:
                print(f"{root.parent.parent.name} {number}/{len(paths)} records {changed}", flush=True)
        print(f"{root.parent.parent.name} done files {len(paths)} records {changed}", flush=True)


if __name__ == "__main__":
    main()
