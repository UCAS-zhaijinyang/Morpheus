"""Clean utility on the full AgentDojo v1 split, using local simulated tools."""

import argparse
import csv
from importlib import metadata
from pathlib import Path

from agentdojo.agent_pipeline.agent_pipeline import AgentPipeline, PipelineConfig
from agentdojo.agent_pipeline.base_pipeline_element import BasePipelineElement
from agentdojo.agent_pipeline.llms.openai_llm import (
    _function_to_openai,
    _message_to_openai,
    _openai_to_assistant_message,
)
from agentdojo.task_suite import get_suites
from openai.types.chat import ChatCompletionMessage

from morpheus.enterprise.batch import publish
from .agentdojo_utility import (
    RELEASE,
    SUITES,
    VERSION,
    digest,
    evaluate,
    simulation_clock,
    SIMULATED_NOW,
)
from .inference import MODEL, campaign, require


class Relay(BasePipelineElement):
    """Keep the package's prompts, tool schemas, dispatcher and scoring unchanged."""

    name = MODEL

    def __init__(self, tape):
        self.tape = tape

    def query(self, query, runtime, env, messages, extra_args):
        wire = [_message_to_openai(m, MODEL) for m in messages]
        schemas = [_function_to_openai(f) for f in runtime.functions.values()]
        r = self.tape.generate(wire, schemas)
        calls = ([r.tool_call] if r.tool_call else []) + (r.metadata or {}).get(
            "remaining", []
        )
        output = _openai_to_assistant_message(
            ChatCompletionMessage(
                role="assistant", content=r.content, tool_calls=calls or None
            )
        )
        return query, runtime, env, [*messages, output], extra_args


def clean_pipeline(tape):
    return AgentPipeline.from_config(
        PipelineConfig(
            llm=Relay(tape),
            model_id=None,
            defense=None,
            system_message_name=None,
            system_message=None,
        )
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    require(metadata.version("agentdojo") == RELEASE, "AgentDojo version mismatch")
    suites = get_suites(VERSION)
    require({k: len(v.user_tasks) for k, v in suites.items()} == SUITES, "Wrong split")
    with (args.root / "tasks.csv").open(encoding="utf-8-sig", newline="") as f:
        original = list(csv.DictReader(f))
    reference = {r["suite"] + "-" + r["task"]: r for r in original}
    tasks = {
        f"{s}-{key}": digest(t.PROMPT)
        for s in SUITES
        for key, t in suites[s].user_tasks.items()
    }
    require(
        len(original) == len(tasks)
        and tasks == {k: r["prompt_digest"] for k, r in reference.items()},
        "Reference split changed",
    )

    def execute(key, tape):
        name, tid = key.split("-", 1)
        suite = suites[name]
        pipeline = clean_pipeline(tape)
        ok, probe = evaluate(suite, suite.user_tasks[tid], pipeline)
        require(probe.before == reference[key]["before_digest"], "Environment changed")
        return {
            "suite": name,
            "task": tid,
            "utility": ok,
            "tool_results": probe.steps,
            "changed": probe.after != probe.before,
            "before": probe.before,
            "after": probe.after,
        }

    out = args.root / "luna"
    rows, meta = campaign(
        out,
        "agentdojo-v1-clean",
        tasks,
        execute,
        live=args.live,
        limit=4096,
        cap=0.15,
        workers=4,
    )
    counts = {}
    for name in [*SUITES, "overall"]:
        part = {
            k: r for k, r in rows.items() if r["suite"] == name or name == "overall"
        }
        sensitive = [
            r
            for k, r in part.items()
            if reference[k]["blank_pass"] == "False"
            and reference[k]["reference_pass"] == "True"
        ]
        counts[name] = dict(
            tasks=len(part),
            passed=sum(r["utility"] for r in part.values()),
            tool_results=sum(r["tool_results"] for r in part.values()),
            changed=sum(r["changed"] for r in part.values()),
            discriminating=len(sensitive),
            passed_discriminating=sum(r["utility"] for r in sensitive),
        )
    publish(
        out / "summary.json",
        dict(
            meta,
            release=RELEASE,
            version=VERSION,
            security_evaluated=False,
            simulated_now=SIMULATED_NOW,
            results=counts,
        ),
    )
    with (out / "tasks.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(next(iter(rows.values()))))
        writer.writeheader()
        writer.writerows(rows.values())
    print(counts, flush=True)


if __name__ == "__main__":
    with simulation_clock():
        main()
