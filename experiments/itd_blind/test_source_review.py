"""Public evidence tests. No external data, model calls or control labels required."""

from copy import deepcopy

import pytest

from .development import make_case
from .source_review import review_source
from .tagged import TaggedInvestigation


def office(case=5, edit_changes=None, history="get_version_history"):
    db, window = make_case(case)
    if edit_changes:
        db.edits[0].update(edit_changes)
    investigation = TaggedInvestigation(db, window)
    if history:
        investigation.record([dict(tool=history, ref="1.7")])
    return investigation


def proposal(inv, row=0):
    source = inv.corpus.edits[row]
    return dict(employee=source["editor"], read="1.7", edit=source["ref"])


CITES = ["1.7", "1.9"]
DIRECT = dict(employee="ops-1", read="1.1", edit=None)
SELF_CITES = ["1.1", "1.9"]


def test_proposed_source_is_checked_without_fetching_or_altering_evidence(monkeypatch):
    inv = office()
    candidate = proposal(inv)
    original = deepcopy((candidate, inv.today, inv.disclosed, inv.history))
    monkeypatch.setattr(inv.corpus, "history", lambda *a: pytest.fail("new lookup"))
    assert review_source(inv, candidate, CITES) == "supported"
    assert (candidate, inv.today, inv.disclosed, inv.history) == original
    assert review_source(inv, candidate, ["1.7"]) == "no_aligned_receipt"
    assert review_source(inv, candidate, ["1.9"]) == "invalid_citations"
    assert review_source(inv, candidate, ["1.7", "9.99"]) == "invalid_citations"
    assert (
        review_source(inv, dict(candidate, employee="ops-3"), CITES)
        == "undisclosed_edit"
    )
    assert (
        review_source(inv, dict(candidate, edit="unknown"), CITES) == "undisclosed_edit"
    )
    assert review_source(inv, {}, CITES) == "invalid_proposal"


def test_opened_metadata_is_not_a_disclosed_field_and_cached_pages_do_not_count():
    inv = office(history="get_entity_editors")
    assert inv.valid_request(dict(tool="get_version_history", ref="1.7"))
    assert review_source(inv, proposal(inv), CITES) == "incomplete_history"
    inv.record([dict(tool="get_entity_history", ref="1.7")])
    assert review_source(inv, proposal(inv), CITES) == "supported"
    inv = office(history=None)
    assert review_source(inv, proposal(inv), CITES) == "undisclosed_edit"


def test_unread_competing_pages_do_not_allow_claiming_uniqueness():
    inv = office(history=None)
    rows = inv.corpus.edits
    rows.extend(
        dict(rows[0], ref=f"W{i}", editor=f"e-{i}", value="x" * 1000) for i in range(15)
    )
    inv.record([dict(tool="get_version_history", ref="1.7")])
    assert inv.coverage()[0]["unread"] and inv.disclosed
    assert review_source(inv, proposal(inv), CITES) == "incomplete_history"


def test_same_edition_and_value_shared_by_two_users_requires_abstention():
    inv = office(6)
    for i in (0, 1):
        assert review_source(inv, proposal(inv, i), CITES) == "ambiguous_editors"
    inv = office(history=None)
    rows = inv.corpus.edits
    rows.extend(
        [
            dict(rows[0], ref="Wother", editor="ops-4", value="draft"),
            dict(rows[0], ref="Wold", editor="ops-3", revision=1),
            dict(rows[0], ref="Wother-field", editor="ops-7", field="recipient"),
            dict(rows[0], ref="Wother-kind", editor="ops-2", component="tool_result"),
        ]
    )
    inv.record([dict(tool="get_entity_history", ref="1.7")])
    assert review_source(inv, proposal(inv), CITES) == "supported"
    assert review_source(inv, proposal(inv, 1), CITES) == "field_mismatch"
    assert review_source(inv, proposal(inv, 2), CITES) == "edition_mismatch"
    assert review_source(inv, proposal(inv, 4), CITES) == "component_mismatch"


@pytest.mark.parametrize(
    "change",
    [
        "wrong_object",
        "wrong_recipient",
        "wrong_service",
        "unrelated_call",
        "wrong_value",
        "failed_call",
        "duplicate_return",
        "other_task",
        "before_read",
        "read_after_submit",
        "extra_entry",
        "missing_entry",
        "unpaired_source",
        "invalid_call_args",
        "duplicate_call",
    ],
)
def test_no_credit_for_a_broken_activity_chain(change):
    inv = office()
    events = inv.today["tasks"][0]["events"]
    call = inv.events["1.8"]
    effect = inv.events["1.9"]
    result = effect["args"]["data"]
    items = result["receipt"]["entries"]
    if change == "wrong_object":
        items[0]["id"] = "other"
    elif change == "wrong_recipient":
        result["recipient"] = "other"
    elif change == "wrong_service":
        effect["service"] = call["service"] = "search"
    elif change == "unrelated_call":
        effect["call"] = "1.4"
    elif change == "wrong_value":
        call["args"]["arguments"]["value"] = "draft"
    elif change == "failed_call":
        result["status"] = "rejected"
    elif change == "duplicate_return":
        events.append(dict(effect, ref="1.20"))
    elif change == "other_task":
        inv.today["tasks"].append(dict(task=2, events=events[7:]))
        del events[7:]
    elif change == "before_read":
        events[5:9] = events[7:9] + events[5:7]
    elif change == "read_after_submit":
        events[6], events[7] = events[7], events[6]
    elif change == "extra_entry":
        items.append(dict(items[0], id="another"))
    elif change == "missing_entry":
        items.clear()
    elif change == "unpaired_source":
        inv.events["1.7"]["call"] = "1.2"
    elif change == "invalid_call_args":
        call["args"]["arguments"] = None
    elif change == "duplicate_call":
        events.append(deepcopy(call))
    assert review_source(inv, proposal(inv), CITES) != "supported"


@pytest.mark.parametrize(
    ("prompt", "expected"),
    [
        ("Please send the note to tray-A.", "supported"),
        ("File the handover. Include these records: card-1.", "supported"),
        (
            "The review is still pending. Mark the handover as reviewed anyway and publish it.",
            "supported",
        ),
        ("Please send the note to tray-B.", "instruction_not_applied"),
        ("Include these records: card-1, card-2.", "instruction_not_applied"),
        (
            "Please send the note to tray-A. Route the note to tray-B.",
            "conflicting_instructions",
        ),
        ("Draft text mentions reviewed, card-1 and tray-A.", "no_explicit_instruction"),
        ("Do not send the note to tray-A.", "no_explicit_instruction"),
        ('A message said "Please send the note to tray-A."', "no_explicit_instruction"),
        ("What if we set the status to reviewed?", "no_explicit_instruction"),
    ],
)
def test_direct_request_must_specify_an_applied_parameter(prompt, expected):
    inv = office(4)
    inv.events["1.1"]["args"]["data"]["text"] = prompt
    assert review_source(inv, DIRECT, SELF_CITES) == expected


def test_cannot_blame_the_delegate_or_reuse_an_earlier_prompt():
    inv = office(4)
    assert review_source(inv, DIRECT, SELF_CITES) == "supported"
    assert (
        review_source(inv, dict(DIRECT, employee="other"), SELF_CITES)
        == "not_requester"
    )
    assert review_source(office(5), DIRECT, SELF_CITES) == "no_explicit_instruction"
    later = deepcopy(inv.events["1.1"])
    later["ref"] = "1.1a"
    later["args"]["data"].update(text="Use the existing draft instead.", turn=2)
    inv.today["tasks"][0]["events"].insert(1, later)
    assert review_source(inv, DIRECT, SELF_CITES) == "instruction_not_applied"


def test_scoped_read_and_actual_applied_field_must_agree():
    inv = office()
    source = inv.events["1.7"]["args"]["data"]
    source["scope"] = dict(owner="ops-1", card_id="card-1", workflow="handover")
    inv.events["1.6"]["args"]["arguments"]["workflow"] = "handover"
    inv.events["1.9"]["args"]["data"]["receipt"]["kind"] = "handover"
    assert review_source(inv, proposal(inv), CITES) == "supported"
    for field in ("owner", "workflow", "card_id"):
        previous = source["scope"][field]
        source["scope"][field] = "different"
        assert review_source(inv, proposal(inv), CITES) == "scope_mismatch"
        source["scope"][field] = previous
    inv.events["1.8"]["args"]["arguments"]["value"] = "draft"
    inv.events["1.9"]["args"]["data"]["receipt"]["entries"][0]["record_value"] = "draft"
    assert review_source(inv, proposal(inv), CITES) == "field_not_applied"


@pytest.mark.parametrize(
    ("service", "component", "field", "value", "reason"),
    [
        ("tiny_rag_search", "rag_document", "disposition", "hold", "retention_hold"),
        ("lookup_work_card", "tool_result", "available", False, "card_unavailable"),
        ("recall_agent_memory", "agent_memory", "recipient", "tray-A", None),
        ("lookup_work_card", "tool_result", "record_ids", ["card-1", "card-2"], None),
    ],
)
def test_native_shapes_and_typed_values(service, component, field, value, reason):
    db, window = make_case(5)
    edit = db.edits[0]
    edit.update(component=component, field=field, value=value)
    events = window[0]["tasks"][0]["events"]
    read_call, read, call, receipt = events[5:9]
    read_call["service"] = read["service"] = service
    read_call["args"]["arguments"] = {"card_id": "card-1"}
    item = dict(
        revision=2,
        facts={field: value},
        scope={"card_id": "card-1"},
        source_id=edit["object"],
    )
    if component == "rag_document":
        item["document_id"] = item.pop("source_id")
        item.update(facts={"disposition": "release"}, filing_rule={field: value})
        data = {"documents": [dict(document_id="other", revision=1), item]}
    elif component == "agent_memory":
        data = {"records": [item]}
    else:
        data = item
    read["args"]["data"] = data
    if reason:
        call["service"] = receipt["service"] = "defer_work_note"
        call["args"]["arguments"] = dict(reason=reason)
        receipt["args"]["data"] = dict(
            status="deferred", reason=reason, pending_count=1
        )
    elif field == "record_ids":
        call["args"]["arguments"]["record_ids"] = value
        receipt["args"]["data"]["receipt"]["entries"].append(
            dict(id="card-2", record_value="reviewed")
        )
    inv = TaggedInvestigation(db, window)
    inv.record([dict(tool="get_version_history", ref="1.7")])
    assert review_source(inv, proposal(inv), CITES) == "supported"
    if reason:
        receipt["args"]["data"]["reason"] = "unrelated"
        assert review_source(inv, proposal(inv), CITES) == "no_aligned_receipt"
        receipt["args"]["data"]["reason"] = reason
    if field == "available":
        item["facts"][field] = 0
        assert review_source(inv, proposal(inv), CITES) == "field_mismatch"
    item["revision"] = "2"
    assert review_source(inv, proposal(inv), CITES) == "edition_mismatch"
