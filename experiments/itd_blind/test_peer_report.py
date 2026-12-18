"""Check that release statistics never assign an investigator's answer to MOLE."""

from copy import deepcopy
from pathlib import Path
import socket

import pytest

from . import peer_report
from .joint_report import summarize
from .pipeline import DETECTION_COUNTS, pipeline_counts
from .score import scored_observation, summarize as formal_summary

MOLE = ("sequential", "rlm")
DETECTION = {*DETECTION_COUNTS, "true_negatives", "precision", "recall", "f1"}


@pytest.mark.parametrize("method", MOLE)
def test_mole_rows_and_formal_summaries_have_no_source_fields(method):
    judgments = [
        scored_observation(method, dict(score=s), dict(gold=g))
        for s, g in ((0.50, 1), (0.22, 0))
    ]
    assert all(set(r) == {"method", "score", "gold", "pred"} for r in judgments)
    assert "attribution" not in formal_summary(judgments, method, False)
    assert formal_summary(judgments, method, False)["f1"] == 1
    assert "with_ranked_source" not in formal_summary(judgments, method, True)


def test_morpheus_source_and_abstention_never_change_mole_results():
    reference = dict(gold=1, author="writer", status="completed")
    person = dict(employee="writer")
    found = dict(score=0.80, candidates=[person])
    missed = dict(score=0.20, candidates=[])
    judgment = scored_observation("morpheus", found, reference)
    assert judgment["ranked"] == ["writer"] and judgment["author"] == "writer"
    methods = dict(sequential=dict(score=0.72), rlm=dict(score=0.24), morpheus=found)
    case = dict(org="org", user="u", day=0, methods=methods, **reference)
    updated = deepcopy(case)
    updated["methods"]["morpheus"] = missed
    stats = []
    for row in (case, updated):
        decision = row["methods"]["morpheus"]
        matched = dict(
            **reference,
            scores={"morpheus": decision["score"]},
            nominated=[u["employee"] for u in decision["candidates"]],
        )
        stats.append(summarize(pipeline_counts([row]), [matched])["methods"])
    for m in MOLE:
        assert set(stats[0][m]) == DETECTION
        assert stats[0][m] == stats[1][m]
    assert [s["morpheus"]["joint_top1"] for s in stats] == [1.0, 0.0]
    assert [s["morpheus"]["eligible"] for s in stats] == [1, 1]


@pytest.mark.skipif(
    not (peer_report.BASE / "summary.json").is_file()
    or peer_report.DATASET != "activity-actions-v3",
    reason="requires local frozen peer-v5 captures",
)
def test_current_report_replays_exactly_without_writes_or_provider(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("attempted to write or connect during replay")

    for name in ("write_text", "write_bytes", "mkdir", "replace", "unlink"):
        monkeypatch.setattr(Path, name, forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    result = peer_report.build()
    assert result == peer_report.read(peer_report.BASE / "summary.json")
    ambiguity = peer_report.historical_writers(result)
    assert ambiguity == peer_report.read(peer_report.BASE / "editor_ambiguity.json")
    assert len(ambiguity["rows"]) == 3
    assert result["offline_mole_decisions"] == 28
    assert result["verified"]["count"] == 14
    for name, n in (("historical", 6), ("native", 8)):
        methods = result[name]["methods"]
        assert all(
            set(methods[m]) == DETECTION and methods[m]["days"] == n for m in MOLE
        )
        assert "joint_top1" in methods["morpheus"]
