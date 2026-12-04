"""Compatibility exports for integrations written before TinyAgent migration.

Morpheus-Harness uses :mod:`tinyagent_runtime` for model calls and
:mod:`tinyagent_audit` for the historical handoff audit projection.  This
module remains import-compatible for existing analysis scripts, but it does
not implement another model or tool runtime.
"""

from morpheus.model.tinyagent import (
    harness_text_backend,
    harness_text_provenance,
    run_text_prompt,
)
from morpheus.recording.tinyagent_audit import (
    HarnessRun,
    _semantic_steps,
    run_human_tool_task,
    run_prompt,
)

__all__ = [
    "HarnessRun",
    "harness_text_backend",
    "harness_text_provenance",
    "run_human_tool_task",
    "run_prompt",
    "run_text_prompt",
]
