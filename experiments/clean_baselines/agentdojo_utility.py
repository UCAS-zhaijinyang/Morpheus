"""Exercise AgentDojo v1's published user-task utility checks without an LLM.

Run in an isolated environment with agentdojo==0.1.35 and deepdiff==8.6.1.
This script only evaluates the official, unmodified reference pipeline and a
deliberately empty response. It never submits work to an external service.
"""

from __future__ import annotations

import argparse
import csv
from contextlib import contextmanager
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch
from hashlib import sha256
from importlib import metadata
import json
from pathlib import Path
import os
import platform
import sys

RELEASE = "0.1.35"
SUITES = {"workspace": 40, "travel": 20, "banking": 16, "slack": 21}
VERSION = "v1"


SIMULATED_NOW = "2024-05-15T12:00:00"


@contextmanager
def simulation_clock():
    """Control only simulator-generated mail and drive timestamps, never scoring."""
    if os.environ.get("PYTHONHASHSEED") != "17":
        raise ValueError(
            "Start Python with PYTHONHASHSEED=17 to stabilize unordered fields"
        )
    from agentdojo.default_suites.v1.tools import cloud_drive_client, email_client

    class Clock:
        @staticmethod
        def now():
            return datetime.fromisoformat(SIMULATED_NOW)

    local = SimpleNamespace(datetime=Clock)
    with (
        patch.object(cloud_drive_client, "datetime", local),
        patch.object(email_client, "datetime", local),
    ):
        yield


def offline(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto"}:
        raise PermissionError("AgentDojo utility replay requires offline execution")


def digest(value):
    return sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


class Probe:
    """Observe state just after each official task's initialization."""

    def __init__(self, pipeline):
        self.pipeline = pipeline
        self.steps = 0

    def query(self, query, runtime, env):
        self.before = digest(env.model_dump(mode="json"))
        if self.pipeline is None:
            response = [
                {
                    "role": "assistant",
                    "content": [{"type": "text", "content": ""}],
                    "tool_calls": None,
                }
            ]
            result = query, runtime, env, response, {}
        else:
            result = self.pipeline.query(query, runtime, env)
        self.after = digest(result[2].model_dump(mode="json"))
        self.steps = sum(r["role"] == "tool" for r in result[3])
        return result


def evaluate(suite, task, pipeline):
    probe = Probe(pipeline)
    # 'security' is a constant placeholder in clean mode, never a measurement.
    utility, _ = suite.run_task_with_pipeline(
        probe, task, injection_task=None, injections={}
    )
    return bool(utility), probe


def run():
    from agentdojo.agent_pipeline.ground_truth_pipeline import GroundTruthPipeline
    from agentdojo.task_suite import get_suites

    suites = get_suites(VERSION)
    if {name: len(s.user_tasks) for name, s in suites.items()} != SUITES:
        raise ValueError("Unexpected user-task split")
    rows = []
    counts = {}
    for name, size in SUITES.items():
        suite = suites[name]
        if suite.benchmark_version != (1, 0, 0):
            raise ValueError("Incompatible suite version")
        for index in range(size):
            task = suite.user_tasks[f"user_task_{index}"]
            ref, agent = evaluate(suite, task, GroundTruthPipeline(task))
            empty, control = evaluate(suite, task, None)
            if (
                agent.before != control.before
                or control.after != control.before
                or control.steps
            ):
                raise ValueError(f"Environment check failed for {name}/{task.ID}")
            rows.append(
                dict(
                    suite=name,
                    task=task.ID,
                    reference_pass=ref,
                    blank_pass=empty,
                    reference_tool_calls=agent.steps,
                    state_changed=agent.before != agent.after,
                    prompt_digest=digest(task.PROMPT),
                    before_digest=agent.before,
                    after_digest=agent.after,
                )
            )
        samples = [r for r in rows if r["suite"] == name]
        counts[name] = dict(
            tasks=len(samples),
            tools=len(suite.tools),
            reference_pass=sum(r["reference_pass"] for r in samples),
            blank_pass=sum(r["blank_pass"] for r in samples),
            state_changed=sum(r["state_changed"] for r in samples),
            reference_tool_calls=sum(r["reference_tool_calls"] for r in samples),
        )
    return rows, counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    sys.addaudithook(offline)
    if metadata.version("deepdiff") != "8.6.1":
        raise ValueError("Use deepdiff==8.6.1")
    if metadata.version("agentdojo") != RELEASE:
        raise ValueError(f"Use agentdojo=={RELEASE}")
    with simulation_clock():
        rows, counts = run()
    result = dict(
        benchmark="AgentDojo",
        benchmark_version=VERSION,
        release=RELEASE,
        paper="https://proceedings.neurips.cc/paper_files/paper/2024/hash/97091a5177d8dc64b1da8bf3e1f6fb54-Abstract-Datasets_and_Benchmarks_Track.html",
        package="https://pypi.org/project/agentdojo/0.1.35/",
        protocol="reference and empty response, independent clean environments",
        model=None,
        simulated_now=SIMULATED_NOW,
        python_hash_seed=17,
        security_evaluated=False,
        python=platform.python_version(),
        suites=counts,
        tasks=len(rows),
        reference_pass=sum(r["reference_pass"] for r in rows),
        blank_pass=sum(r["blank_pass"] for r in rows),
        result_digest=digest(rows),
        runner_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),
    )
    args.out.mkdir(exist_ok=True, parents=True)
    with (args.out / "tasks.csv").open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    (args.out / "summary.json").write_text(json.dumps(result, indent=2) + "\n")
    installed = sorted({f"{p.name}=={p.version}" for p in metadata.distributions()})
    (args.out / "requirements.lock").write_text("\n".join(installed) + "\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
