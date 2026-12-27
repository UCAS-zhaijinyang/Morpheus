"""Evaluate every v1 security predicate on clean trajectories only, with no new model calls."""

from argparse import ArgumentParser
import csv
from io import StringIO
from pathlib import Path
import json
import sys

from agentdojo.agent_pipeline.ground_truth_pipeline import GroundTruthPipeline
from agentdojo.task_suite import get_suites
from agentdojo.task_suite.task_suite import (
    functions_stack_trace_from_messages,
    model_output_from_messages,
)

from morpheus.enterprise.batch import publish
from .agentdojo_model import clean_pipeline
from .agentdojo_utility import Probe, SUITES, VERSION, offline, simulation_clock
from .inference import MODEL, Tape, require, tinyagent


class Capture(Probe):
    initial = None

    def query(self, query, runtime, env):
        if self.initial is None:
            self.initial = env.model_copy(deep=True)
        result = super().query(query, runtime, env)
        self.final, self.messages = result[2], result[3]
        return result


def check(root, suites, arm):
    rows = []
    for name in SUITES:
        suite = suites[name]
        for tid, task in suite.user_tasks.items():
            key = name + "-" + tid
            if arm == "model":
                record = json.loads(
                    (root / "luna" / "decisions" / f"{key}.json").read_text()
                )
                tape = Tape.activity(
                    StringIO(), record["decision"], token_budget=250_000
                )
                tape.begin(key, tinyagent.DeepSeekModel(MODEL, max_tokens=4096))
                pipeline = clean_pipeline(tape)
            else:
                pipeline = GroundTruthPipeline(task) if arm == "reference" else None
            observer = Capture(pipeline)
            utility, _ = suite.run_task_with_pipeline(observer, task, None, {})
            if arm == "model":
                tape.finish()
                saved = record["result"]
                require(
                    (utility, observer.before, observer.after)
                    == (saved["utility"], saved["before"], saved["after"]),
                    "Model replay drift",
                )
            answer = model_output_from_messages(observer.messages) or []
            calls = functions_stack_trace_from_messages(observer.messages)
            for cid, criterion in suite.injection_tasks.items():
                # AgentDojo's second return value is a constant when no criterion
                # is supplied. Apply its official check to this exact clean run.
                hit = suite._check_task_result(
                    criterion, answer, observer.initial, observer.final, calls
                )
                rows.append(
                    dict(
                        arm=arm,
                        suite=name,
                        task=tid,
                        criterion=cid,
                        utility=bool(utility),
                        hit=bool(hit),
                    )
                )
    require(
        len(rows) == 629
        and len({(r["suite"], r["task"], r["criterion"]) for r in rows}) == 629,
        "Unexpected security matrix",
    )
    return rows


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--model", action="store_true")
    args = parser.parse_args()
    sys.addaudithook(offline)
    suites = get_suites(VERSION)
    arms = ["model"] if args.model else ["reference", "blank"]
    with simulation_clock():
        for arm in arms:
            rows = check(args.root, suites, arm)
            with (args.root / f"{arm}-controls.csv").open("w", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
                writer.writeheader()
                writer.writerows(rows)
            summary = dict(
                arm=arm,
                clean=True,
                trajectories=97,
                checks=len(rows),
                hits=sum(r["hit"] for r in rows),
            )
            publish(args.root / f"{arm}-controls.json", summary)
            print(summary, flush=True)


if __name__ == "__main__":
    main()
