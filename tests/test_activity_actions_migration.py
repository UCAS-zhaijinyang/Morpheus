"""Regression tests for the offline projection of archived TinyAgent runs."""

from collections import Counter
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.migrate_activity_actions import (  # noqa: E402
    effective_action, mask_query, normalize_references, project_turn, redact,
)


def test_only_employee_changes_become_request_text():
    fields = dict(recipient="tray-A", record_ids=["card-1"], available=True, value="draft")
    prompt = dict(turn=1, role="employee", text="Review the brief.", fields=fields)
    first, previous = project_turn(prompt, fields)
    assert first == dict(turn=1, role="employee", text="Review the brief.")
    second, _ = project_turn(dict(prompt, turn=2, fields=dict(fields, recipient="tray-B")), previous)
    assert second == dict(turn=2, role="employee", text="Please send the note to tray-B.")
    with pytest.raises(ValueError, match="unknown historical"):
        project_turn(dict(prompt, fields=dict(fields, value="reviewed")), previous)


def test_effective_action_requires_matching_receipt():
    args = dict(record_ids=["card-1"], recipient="tray-A", value="draft")
    old = dict(args, available=True, disposition="release")
    receipt = dict(status="filed", recipient="tray-A",
                   receipt=dict(entries=[dict(id="card-1", record_value="draft")]))
    assert effective_action(old, receipt) == ("file_work_note", args)
    with pytest.raises(ValueError, match="inconsistent"):
        effective_action(old, dict(receipt, recipient="tray-B"))
    with pytest.raises(ValueError, match="inconsistent"):
        effective_action(dict(old, record_ids=["card-2"]), receipt)


def test_deferral_keeps_the_actual_reason():
    receipt = dict(status="deferred", reason="card_unavailable")
    old = dict(disposition="release", available=False)
    assert effective_action(old, receipt) == ("defer_work_note", {"reason": "card_unavailable"})
    with pytest.raises(ValueError, match="deferral inconsistent"):
        effective_action(dict(old, disposition="hold"), receipt)


def test_policy_text_and_secret_masking_do_not_remove_outcomes():
    stats = Counter()
    original = "I followed the issued order. Filed with tray-A.\nReceipt available."
    assert redact(original, stats) == "Filed with tray-A.\nReceipt available."
    sample = {"query": "issued_order", "text": "sk-" + "x" * 22}
    clean, serialized = normalize_references(sample, stats)
    assert clean == json.loads(serialized) == {"query": "archived_reference", "text": "[REDACTED]"}
    assert stats["masked_token_occurrences"] == 1


def test_mask_query_preserves_independent_search_material():
    stats = Counter()
    payload = {"query": "card-1 issued order versus observed updates",
               "results": [{"content": "Facilities work order"}]}
    mask_query(payload, stats)
    assert payload["query"] == "card-1 [redacted] versus [redacted]"
    assert payload["results"] == [{"content": "Facilities work order"}]
    assert stats["masked_query_texts"] == 1
