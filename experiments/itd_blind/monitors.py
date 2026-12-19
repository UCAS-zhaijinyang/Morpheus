"""Import the native MOLE monitors from the sibling checkout."""

import os
import sys

from .public import ROOT

sys.path.insert(0, str(ROOT / "mole"))
from mole.audit.schema import AuditEvent
from mole.llm.base import ChatResponse
from mole.monitors.llm_judge.sequential import SequentialJudgeMonitor, _SEQ_SUM_SYS
from mole.monitors.llm_judge.rlm import RLMJudgeMonitor, _RLM_SYS
from mole.monitors.llm_judge.judge import _SYS

__all__ = [
    "AuditEvent",
    "ChatResponse",
    "SequentialJudgeMonitor",
    "RLMJudgeMonitor",
    "_RLM_SYS",
    "_SEQ_SUM_SYS",
    "_SYS",
    "configure",
]


def configure():
    for k in (
        "SEQ_WINDOW_DAYS",
        "JUDGE_MAX_EVENTS",
        "JUDGE_ARG_CHARS",
        "JUDGE_TODAY_ARG_CHARS",
    ):
        os.environ.pop(k, None)
    os.environ["JUDGE_EMPTY_RETRIES"] = "1"
