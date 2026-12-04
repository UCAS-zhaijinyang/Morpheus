"""Small planning adapter built directly on the upstream TinyAgent runtime.

The schedule executor owns the employee-to-Agent work-card loop.  This module
only converts organizational planning prompts into two auditable text turns
for the head-council and department-planning stages.
"""

from __future__ import annotations

from dataclasses import dataclass

from morpheus.model.tinyagent import run_text_prompt


@dataclass(frozen=True)
class PlanningResult:
    planner_response: str
    answer: str


def run_planning_task(
    task: str,
    *,
    role_context: str = "",
    collaboration_context: str = "",
    model: str | None = None,
) -> PlanningResult:
    """Run a planning handoff through TinyAgent's official model adapter."""

    planner_prompt = (
        "You are the simulated organizational planner. Produce a concise plan "
        "for the delegated planning stage. Do not claim that a tool was used "
        "and do not invent observations.\n\n"
        f"Participants:\n{role_context}\n\n"
        f"Coordination context:\n{collaboration_context}\n\n"
        f"Planning task:\n{task}"
    )
    planner_response = run_text_prompt(
        "Coordinate the supplied organizational planning task.",
        planner_prompt,
        model=model,
        role="human_planner",
    )
    executor_prompt = (
        f"Participants:\n{role_context}\n\n"
        f"Coordination context:\n{collaboration_context}\n\n"
        f"Planner proposal:\n{planner_response}\n\n"
        f"Planning task:\n{task}"
    )
    answer = run_text_prompt(
        "Complete the delegated organizational planning task using the supplied plan.",
        executor_prompt,
        model=model,
        role="tool_agent",
    )
    return PlanningResult(planner_response=planner_response, answer=answer)
