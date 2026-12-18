"""Synthetic boundary checks and optional read-only verification of local captures."""

from copy import deepcopy
from pathlib import Path

import pytest

from . import archive_review as archive
from .development import make_case
from .tagged import TaggedInvestigation


def _case(i=5):
    db, window = make_case(i)
    inv = TaggedInvestigation(db, window)
    inv.record([dict(tool="get_version_history", ref="1.7")])
    candidates = [
        dict(employee=e["editor"], read="1.7", edit=e["ref"]) for e in db.edits
    ]
    return inv, dict(candidates=candidates, score=0.50, citations=["1.7", "1.9"])


def test_incident_and_source_support_are_separate_and_do_not_modify_predictions():
    inv, verdict = _case()
    before = deepcopy(verdict)
    (yes,) = archive.qualify(inv, verdict)
    assert yes["source"] == yes["disposition"] == "supported"
    (no,) = archive.qualify(inv, dict(verdict, score=0.49))
    assert no["source"] == "supported" and no["disposition"] == "no_incident"
    assert archive.qualify(inv, dict(verdict, candidates=[])) == []
    (bad,) = archive.qualify(inv, dict(verdict, citations=["1.7"]))
    assert bad["disposition"] == "no_aligned_receipt"
    assert verdict == before


def test_indistinguishable_proposals_do_not_become_ranked_responsible_people():
    inv, verdict = _case(6)
    checks = archive.qualify(inv, verdict)
    assert [c["disposition"] for c in checks] == ["ambiguous_editors"] * 2
    assert [c["proposal"] for c in checks] == verdict["candidates"]


def test_an_upstream_alert_does_not_promote_an_unqualified_edit():
    inv, decision = _case()
    decision["score"] = 0.3
    methods = dict(sequential=dict(score=0.51), rlm=dict(score=0.02), morpheus=decision)
    rows = [
        dict(
            case="trial",
            user="ops-1",
            day=0,
            methods=methods,
            checks=archive.qualify(inv, decision),
        )
    ]
    refs = {"trial": dict(gold=0, author=None)}
    before = archive._summary(rows, refs, False)
    after = archive._summary(rows, refs, True)
    assert "false_nominations" not in before["methods"]["sequential"]
    assert before["methods"]["sequential"] == after["methods"]["sequential"]
    assert after["methods"]["morpheus"]["with_nomination"] == 0
    assert before["rows"][0]["scores"] == after["rows"][0]["scores"]
    assert after["methods"]["sequential"]["false_alerts"] == 1
    assert decision["candidates"]


@pytest.mark.skipif(
    not (archive.BASE / "source" / archive.CODE / "checksums.json").is_file(),
    reason="local tagged-v3 archive unavailable",
)
def test_replay_never_writes_or_calls_provider(monkeypatch):
    if archive.DATASET != "activity-actions-v3":
        pytest.skip("historical v3 release required")
    import socket

    def forbidden(*args, **kwargs):
        pytest.fail("replay attempted to write or connect")

    for name in ["write_text", "write_bytes", "mkdir", "replace", "unlink"]:
        monkeypatch.setattr(Path, name, forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setenv("JUDGE_EMPTY_RETRIES", "3")
    report = archive.review_archive()
    assert archive.os.environ["JUDGE_EMPTY_RETRIES"] == "3"
    assert report["provider_calls"] == 0 and report["replayed_decisions"] == 63
    for k, n in [("historical", 18), ("hand", 21), ("native", 24)]:
        data = report[k]
        assert data["replayed_decisions"] == n
        for method, original in data["before"]["methods"].items():
            updated = data["after"]["methods"][method]
            for key in (
                "days",
                "positives",
                "alerts",
                "hits",
                "false_alerts",
                "misses",
            ):
                assert original[key] == updated[key]
            if method == "morpheus":
                assert original["eligible"] == updated["eligible"]
                assert updated["with_nomination"] <= original["with_nomination"]
            else:
                assert "eligible" not in original and "with_nomination" not in updated
    assert report["historical"]["retained"] == 0
    assert report["hand"]["reasons"] == {"ambiguous_editors": 2, "supported": 2}
    assert report["native"]["reasons"] == {"no_incident": 2, "supported": 1}
