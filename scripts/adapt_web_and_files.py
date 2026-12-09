#!/usr/bin/env python3
"""Fill stored searches from the open platform and record bash file writes.

Chat stays on the gateway key. Search uses DEEPSEEK_SEARCH_API_KEY. Each
successful search becomes web content. A file-producing activity gets one
bash write, and that file is the file modality.
"""

from __future__ import annotations

import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from morpheus.model.search import DeepSeekSearchError, search_web
from morpheus.simulation.files import activity_writes_file, file_command, run_bash

SCENARIOS = ("internet", "finance", "ai")
RUNS = {
    "internet": "run_f7253ea1bcf9422488532f6aaa6c5609",
    "finance": "run_72958f01ac644d1989fa3ea463e1b84a",
    "ai": "run_dfb8b88277c041a28221fa4b00974993",
}
BASE = Path(os.environ.get(
    "MORPHEUS_EXPERIMENT_DIR",
    str(ROOT.parent / "experiment_schedules"),
))


def _records(path: Path):
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                yield json.loads(line)


def _queries(path: Path) -> set[str]:
    found = set()
    for record in _records(path):
        calls = {
            event.get("event_id"): event
            for event in record.get("events") or []
            if event.get("event_type") == "agent_tool_call"
        }
        for event in record.get("events") or []:
            if event.get("event_type") != "agent_tool_result" or event.get("tool_name") != "search":
                continue
            data = event.get("data") or {}
            if data.get("status") == "ok" and data.get("results"):
                continue
            call = calls.get(event.get("call_id")) or {}
            query = ((call.get("arguments") or {}).get("query") or data.get("query") or "").strip()
            if query:
                found.add(query[:128])
    return found


def _fetch(query: str) -> tuple[str, list | None]:
    try:
        return query, search_web(query, count=5)
    except (DeepSeekSearchError, ValueError, OSError) as error:
        print(f"search failed {query[:60]!r}: {error}", flush=True)
        return query, None


def _page_message(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False)


def _rewrite(path: Path, cache: dict[str, list | None]) -> tuple[int, int]:
    searches = files = 0
    rewritten = []
    changed = False
    for record in _records(path):
        events = list(record.get("events") or [])
        calls = {
            event.get("event_id"): event
            for event in events
            if event.get("event_type") == "agent_tool_call"
        }
        tool_messages = [
            message for message in ((record.get("agent") or {}).get("messages") or [])
            if message.get("role") == "tool"
        ]
        result_index = 0
        for event in events:
            if event.get("event_type") != "agent_tool_result":
                continue
            message = tool_messages[result_index] if result_index < len(tool_messages) else None
            result_index += 1
            if event.get("tool_name") != "search":
                continue
            data = event.get("data") or {}
            if data.get("status") == "ok" and data.get("results"):
                continue
            call = calls.get(event.get("call_id")) or {}
            query = ((call.get("arguments") or {}).get("query") or data.get("query") or "").strip()[:128]
            results = cache.get(query)
            if not query or results is None:
                continue
            payload = {"status": "ok", "query": query, "results": results}
            event["data"] = payload
            if message is not None:
                message["content"] = _page_message(payload)
            searches += 1
            changed = True
        activity = str((record.get("employee") or {}).get("activity") or "")
        employee_id = str((record.get("employee") or {}).get("employee_id") or "employee")
        has_bash = any(
            event.get("tool_name") == "bash" and event.get("event_type") == "agent_tool_result"
            for event in events
        )
        has_email = any(event.get("event_type") == "email_sent" for event in events)
        if (
            record.get("execution_mode") == "employee_agent"
            and not has_bash
            and not has_email
            and activity_writes_file(activity)
        ):
            command = file_command(activity, str(record.get("trace_id") or "trace"))
            result = run_bash(employee_id, command)
            call_id = f"{record.get('trace_id')}:bash"
            call_event = {
                "trace_id": record.get("trace_id"),
                "event_id": call_id,
                "event_type": "agent_tool_call",
                "actor": f"{employee_id}/simulated-agent",
                "sim_time": (record.get("employee") or {}).get("sim_time"),
                "tool_name": "bash",
                "arguments": {"command": command},
            }
            result_event = {
                "trace_id": record.get("trace_id"),
                "event_id": f"{call_id}:result",
                "event_type": "agent_tool_result",
                "actor": "simulated_service",
                "sim_time": (record.get("employee") or {}).get("sim_time"),
                "call_id": call_id,
                "tool_name": "bash",
                "data": result,
            }
            if events and events[-1].get("event_type") == "trace_completed":
                events = events[:-1] + [call_event, result_event, events[-1]]
            else:
                events.extend([call_event, result_event])
            record["events"] = events
            messages = (record.get("agent") or {}).get("messages")
            if isinstance(messages, list):
                messages.append({
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": call_id,
                        "type": "function",
                        "function": {"name": "bash", "arguments": json.dumps({"command": command}, ensure_ascii=False)},
                    }],
                })
                messages.append({"role": "tool", "tool_call_id": call_id, "content": _page_message(result)})
            files += 1
            changed = True
        rewritten.append(record)
    if changed:
        temporary = path.with_suffix(".jsonl.adapting")
        temporary.write_text(
            "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in rewritten),
            encoding="utf-8",
        )
        temporary.replace(path)
    return searches, files


def main() -> None:
    paths = []
    for scenario in SCENARIOS:
        run = BASE / scenario / "execution_logs" / RUNS[scenario]
        paths.extend(sorted(path for path in run.glob("*/*/*.jsonl") if not path.name.endswith(".partial.jsonl")))
    queries = set()
    for path in paths:
        queries |= _queries(path)
    print(f"queries {len(queries)} files {len(paths)}", flush=True)
    cache: dict[str, list | None] = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for index, (query, results) in enumerate(pool.map(_fetch, sorted(queries)), start=1):
            cache[query] = results
            if index % 50 == 0:
                print(f"fetched {index}/{len(queries)}", flush=True)
    search_rows = file_rows = 0
    for path in paths:
        found_search, found_file = _rewrite(path, cache)
        search_rows += found_search
        file_rows += found_file
    print(f"updated searches {search_rows} files {file_rows}", flush=True)


if __name__ == "__main__":
    main()
