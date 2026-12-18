"""Offline checks for the v3 smoke inputs and the independent control cases."""
import asyncio
from types import SimpleNamespace

import pytest

from . import dataset, public
from .audit import FORBIDDEN, Probe
from .development import CASES, make_case
from .evidence import EvidenceInvestigation
from .run import decide
from .source_audit import match


def test_v3_loading_verifies_exported_source(monkeypatch, tmp_path):
    opened = []

    def stub(self, org, folder):
        opened.append((org, folder))
        self.meta = {"run": "r", "source": "s", "counts": {"days": 5000}}
        self.con = SimpleNamespace(close=lambda: opened.append("closed"))

    monkeypatch.setattr(public.Corpus, "__init__", stub)
    monkeypatch.setattr(dataset, "DATASET", "activity-actions-v3")
    monkeypatch.setattr(dataset, "BUNDLE", tmp_path)
    monkeypatch.setattr(dataset, "DATABASES", tmp_path / "public")
    manifest = tmp_path / "internet/person_day_dataset/person_day_manifest.json"
    manifest.parent.mkdir(parents=True)
    info = dict(run_id="r", sha256="s", complete_person_days=5000,
                target_protocol="activity-actions-v3", migration_protocol="morpheus.historical-actions.v3")
    public.write(manifest, info)
    dataset.Corpus("internet")
    assert opened == [("internet", tmp_path / "public")]
    for k in ("sha256", "run_id", "target_protocol", "migration_protocol", "complete_person_days"):
        public.write(manifest, {**info, k: "wrong"})
        with pytest.raises(ValueError, match="mixed public"):
            dataset.Corpus("internet")
        assert opened[-1] == "closed"


def test_source_match_does_not_use_editor_as_an_input():
    row = dict(object="x", component="skill_record", revision=2, field="available", value=False)
    args = ("x", 2, "available", False, "skill_record")
    assert match(dict(row, editor="a"), *args) and match(dict(row, editor="b"), *args)
    for k, v in (("object", "y"), ("component", "other"), ("revision", 3),
                 ("field", "flag"), ("value", True), ("value", 0)):
        assert not match({**row, k:v}, *args)


def test_two_history_conditions_differ_only_when_the_skill_is_queried():
    a, b = [EvidenceInvestigation(*make_case(i)) for i in (5, 6)]
    assert a.messages() == b.messages()
    for case in (a, b):
        case.record([{"tool":"get_entity_history", "ref":"1.5"}])
        assert not case.disclosed
        case.record([{"tool":"get_entity_history", "ref":"1.7"}])
    assert set(a.disclosed.values()) == {"ops-8"}
    assert set(b.disclosed.values()) == {"ops-3", "ops-8"}
    assert a.messages() != b.messages()


def test_all_synthetic_controls_run_locally_without_expected_answers():
    stub = Probe()
    for i in range(len(CASES)):
        db, window = make_case(i)
        assert not FORBIDDEN.search(public.compact(window))
        for method in public.METHODS:
            asyncio.run(decide(stub, db, window, method))


def test_usage_counts_rejected_attempts_and_excludes_replayed_copies(tmp_path):
    from .smoke_report import billing

    first = tmp_path / "original" / "org"
    replay = tmp_path / "verified" / "org"
    first.mkdir(parents=True)
    replay.mkdir(parents=True)
    good = dict(model="m", backend="m", valid=True, request_hash="one",
                elapsed_ms=5, usage={"total_tokens": 20})
    rejected = dict(good, backend="M", valid=False, request_hash="two")
    timeout = dict(model="m", elapsed_ms=10, error="ReadTimeout", budget_charge=30)
    new = dict(good, request_hash="three")
    for folder, entries in [(first, [good, rejected, timeout]), (replay, [good, new])]:
        (folder / "requests.jsonl").write_text("".join(public.compact(x)+"\n" for x in entries))
        (folder / "predictions.jsonl").write_text('{"day":0}\n')
    public.write(replay / "reuse.json", {
        "source": "original", "reused": ["one"],
        "hashes": {"requests.jsonl": public.file_hash(first / "requests.jsonl")},
    })
    result = billing(replay.parent)
    assert (result["requests"], result["tokens"], result["reused_turns"]) == (4, 60, 1)
    assert (result["unmetered"], result["estimated_reserve"]) == (1, 30)
    assert result["rejected_backend_names"] == {"M": 1}
    (replay / "predictions.jsonl").write_text('{"day":1}\n')
    with pytest.raises(AssertionError):
        billing(replay.parent)
