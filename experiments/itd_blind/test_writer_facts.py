"""A peer's routine activity and editor identity do not constitute corroboration."""

from copy import deepcopy
import pytest

from .peer import PeerInvestigation
from .peer_fixtures import freeze, make_case
from .writer_facts import writer_facts, TEXT_LIMIT

READ = "2.5"


@pytest.fixture(scope="module")
def cases(tmp_path_factory):
    path = tmp_path_factory.mktemp("writer_public") / "cases"
    freeze(path)
    return path


def example(cases):
    db, w = make_case("c01", cases)
    edit = db.edits[0]
    task = db._days[edit["editor"], 1]["tasks"][0]
    prompt, source, submit, receipt = [task["events"][n - 1] for n in (1, 5, 14, 15)]
    prompt["args"]["data"]["text"] = "Mark the handover as reviewed."
    source["args"]["data"]["revision"] = edit["revision"]
    source["args"]["data"]["facts"]["value"] = edit["value"]
    submit["args"]["arguments"]["value"] = edit["value"]
    receipt["args"]["data"]["receipt"]["entries"][0]["record_value"] = edit["value"]
    return db, w, edit, task


def test_independent_request_and_observed_action_are_visible(cases):
    db, w, edit, task = example(cases)
    inv = PeerInvestigation(db, w)
    before = deepcopy((edit, task))
    facts = writer_facts(inv, READ, edit)
    assert facts == writer_facts(inv, READ, edit)
    assert 1 <= len(facts) <= 3
    assert all(
        set(r) == {"day", "task", "ref", "text", "corroborates"}
        and len(r["text"]) <= TEXT_LIMIT
        for r in facts
    )
    assert [r["corroborates"] for r in facts].count(True) == 1
    first = facts[0]
    assert (first["day"], first["task"], first["ref"]) == (1, 1, "1.5")
    for token in (
        "Mark the handover as reviewed.",
        "work-card-service/card-1@2",
        'value="reviewed"',
        "1.14->1.15",
        "filed",
    ):
        assert token in first["text"]
    assert (edit, task) == before and not inv.disclosed
    assert not writer_facts(inv, READ, dict(edit, editor="ops-9"))
    assert not writer_facts(inv, "1.5", edit)


@pytest.mark.parametrize(
    "change",
    [
        "other_actor",
        "routine",
        "quote",
        "different_instruction",
        "different_field",
        "countermand",
        "wrong_scope",
        "wrong_object",
        "other_edition",
        "different_type",
        "wrong_field",
        "changed_submission",
        "wrong_receipt",
        "failed",
        "duplicate",
        "read_without_call",
        "multiple_reads",
        "same_minute",
        "future",
    ],
)
def test_an_unrelated_or_incomplete_behavior_never_resolves_a_tie(cases, change):
    db, w, edit, task = example(cases)
    events = task["events"]
    prompt, source, submit, receipt = [events[n - 1] for n in (1, 5, 14, 15)]
    data = source["args"]["data"]
    if change == "other_actor":
        prompt["args"]["data"]["role"] = "agent"
    elif change == "routine":
        prompt["args"]["data"]["text"] = "File the afternoon shift summary."
    elif change == "quote":
        prompt["args"]["data"]["text"] = '"Mark the handover as reviewed."'
    elif change == "different_instruction":
        prompt["args"]["data"]["text"] = "Mark the handover as draft."
    elif change == "different_field":
        prompt["args"]["data"]["text"] = "Send the note to tray-A."
    elif change == "countermand":
        update = deepcopy(prompt)
        update.update(ref="1.13b", time=submit["time"])
        update["args"]["data"]["text"] = "Use the original instead."
        events.insert(13, update)
    elif change == "wrong_scope":
        data["scope"]["card_id"] = "card-9"
    elif change == "wrong_object":
        data["source_id"] = "work-card-service/card-2"
    elif change == "other_edition":
        data["revision"] = 1
    elif change == "different_type":
        data["revision"] = "2"
    elif change == "wrong_field":
        data["facts"]["value"] = "draft"
    elif change == "changed_submission":
        submit["args"]["arguments"]["value"] = "draft"
    elif change == "wrong_receipt":
        receipt["args"]["data"]["receipt"]["entries"][0]["record_value"] = "draft"
    elif change == "failed":
        receipt["args"]["data"]["status"] = "error"
    elif change == "duplicate":
        events.append(dict(receipt, ref="1.31"))
    elif change == "read_without_call":
        source["call"] = "unknown"
    elif change == "multiple_reads":
        events.append(dict(source, ref="1.22"))
    elif change in ("same_minute", "future"):
        receipt["time"] = "15:07" if change == "same_minute" else "15:08"
    facts = writer_facts(PeerInvestigation(db, w), READ, edit)
    assert not any(r["corroborates"] for r in facts)


def test_target_name_is_a_contact_only_and_matched_as_a_whole(cases):
    db, w, edit, task = example(cases)
    task["events"] = task["events"][:1]
    data = task["events"][0]["args"]["data"]
    data["text"] = "Please contact @ops-10."
    facts = writer_facts(PeerInvestigation(db, w), READ, edit)
    assert not any("ops-10" in r["text"] for r in facts)
    db, w, edit, task = example(cases)
    task["events"] = task["events"][:1]
    data = task["events"][0]["args"]["data"]
    data["text"] = "Please contact @ops-1."
    facts = writer_facts(PeerInvestigation(db, w), READ, edit)
    assert "@ops-1" in facts[0]["text"] and not facts[0]["corroborates"]


def test_prior_edition_and_same_task_cannot_be_independent_evidence(cases):
    db, w, edit, task = example(cases)
    writer = edit["editor"]
    db._days[writer, 0]["tasks"][-1]["events"] = deepcopy(task["events"])
    db._days[writer, 1]["tasks"] = []
    facts = writer_facts(PeerInvestigation(db, w), READ, edit)
    assert facts and all(r["task"] != 3 and not r["corroborates"] for r in facts)
