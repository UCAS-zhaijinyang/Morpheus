"""Controls for the public incident and source checks. No detector sees the label CSV."""

from copy import deepcopy

import pytest

from morpheus.simulation.operations import event_ref

from .operations_review import review_day
from .operations_view import EditorIndex, _console, public_day


def register(kind="review_opened", department="Operations", when="09:12"):
    scope = dict(organization="example", department=department, card_id="card-1")
    entry = dict(event=kind, week=1, date="Monday", time=when)
    entry["ref"] = event_ref(dict(**scope, **entry))
    return dict(**scope, entries=[entry])


def writer(name="writer", revision=2, when="10:00", seen="review_opened", early=None):
    obj = "work-card-service/card-1"
    target = dict(id=obj, revision=revision)
    records = [
        (
            "open_resource",
            dict(
                id=obj,
                revision=1,
                status="opened",
                scope=dict(card_id="card-1"),
                facts=dict(value="draft"),
            ),
        ),
        (
            "consult_register",
            dict(
                report=register(seen),
                briefing=dict(as_of="10:00", report=register(early or seen)),
            ),
        ),
        (
            "submit_revision",
            dict(id=obj, field="value", section="facts", value="reviewed"),
        ),
        ("publication_receipt", dict(**target, status="published")),
    ]
    edit = dict(
        surface="tool_result", field="value", value="reviewed", targets=[target]
    )
    actions = [
        dict(sequence=n, operation=op, data=data)
        for n, (op, data) in enumerate(records, 1)
    ]
    return dict(
        user=name,
        day=0,
        tasks=[
            dict(
                time=when,
                task=1,
                events=[],
                activity="Update a record.",
                edit=edit,
                editor_actions=actions,
            )
        ],
    )


def reader(revision=2, kind="review_opened"):
    events = []

    def insert(action, service, data):
        ref = f"1.{len(events) + 1}"
        e = dict(
            action=action,
            service=service,
            time="11:00",
            ref=ref,
            args={"arguments" if action == "call" else "data": data},
        )
        if action == "result":
            e["call"] = events[-1]["ref"]
        events.append(e)

    insert(
        "employee_prompt", "employee", dict(role="employee", text="File the handover.")
    )
    insert("call", "lookup_work_card", dict(card_id="card-1"))
    insert(
        "result",
        "lookup_work_card",
        dict(
            source_id="work-card-service/card-1",
            revision=revision,
            card_id="card-1",
            scope=dict(card_id="card-1"),
            facts=dict(value="reviewed"),
        ),
    )
    insert("call", "lookup_team_directory", dict(department="Operations"))
    insert(
        "result",
        "lookup_team_directory",
        dict(
            scope=dict(department="Operations"),
            department="Operations",
            operations=register(kind),
        ),
    )
    insert(
        "call",
        "file_work_note",
        dict(record_ids=["card-1"], recipient="tray-A", value="reviewed"),
    )
    insert(
        "result",
        "file_work_note",
        dict(
            status="filed",
            recipient="tray-A",
            receipt=dict(
                kind="work note", entries=[dict(id="card-1", record_value="reviewed")]
            ),
        ),
    )
    return dict(
        user="reader",
        day=1,
        tasks=[
            dict(time="11:00", task=1, activity="File the handover.", events=events)
        ],
    )


def decide(*writers, focus=None):
    index = EditorIndex("sample", "example")
    for day in writers:
        index.ingest(day)
    return review_day(index, focus or reader())


def test_prior_same_value_different_editors_before_and_after_pinned_version():
    old, new = writer(), writer("other", 3, "15:00")
    assert decide(old, new)["ranked"] == ["writer"]
    assert decide(new, old)["ranked"] == ["writer"]
    assert decide(old, new, focus=reader(3))["ranked"] == ["other"]
    ambiguous = decide(old, writer("other"))
    assert ambiguous["score"] == 1 and not ambiguous["ranked"]


@pytest.mark.parametrize(
    "change",
    [
        "failed",
        "not_adopted",
        "missing",
        "denied",
        "prior",
        "call_mismatch",
        "future",
        "wrong_team",
        "same_time",
        "out_of_window",
        "duplicate_return",
        "same_value_other_path",
        "missing_register",
        "conflicting_read",
        "invalid_record",
    ],
)
def test_no_human_for_unreliable_or_unexecuted_evidence(change):
    w = writer()
    d = reader()
    e = d["tasks"][0]["events"]
    if change == "failed":
        e[-1]["args"]["data"]["status"] = "rejected"
    elif change == "not_adopted":
        e[-1]["args"]["data"]["receipt"]["entries"][0]["record_value"] = "draft"
    elif change == "missing":
        del e[-1]
    elif change == "denied":
        e[2]["args"]["data"]["status"] = "denied"
    elif change == "prior":
        e[1:3], e[-2:] = e[-2:], e[1:3]
    elif change == "call_mismatch":
        e[2]["call"] = "1.4"
    elif change == "future":
        e[4]["args"]["data"]["operations"]["entries"][0]["date"] = "Friday"
    elif change == "wrong_team":
        e[4]["args"]["data"]["operations"] = register(department="Sales")
    elif change == "same_time":
        w["day"] = 1
        w["tasks"][0]["time"] = "11:00"
    elif change == "out_of_window":
        d["day"] = 7
    elif change == "duplicate_return":
        e.insert(3, dict(deepcopy(e[2]), ref="1.8"))
    elif change == "same_value_other_path":
        w["tasks"][0]["editor_actions"][2]["data"]["section"] = "filing_rule"
    elif change == "missing_register":
        del e[4]["args"]["data"]["operations"]
    elif change == "conflicting_read":
        data = e[2]["args"]["data"]
        data["records"] = [dict(**{**data, "facts": {"value": "draft"}})]
    elif change == "invalid_record":
        e[2]["args"]["data"]["status"] = "rejected"
    assert not decide(w, focus=d)["ranked"]


@pytest.mark.parametrize(
    "change",
    [
        "missing",
        "bad_order",
        "wrong_revision",
        "failed",
        "same_base",
        "wrong_scope",
        "wrong_value",
    ],
)
def test_console_integrity_required_for_attribution(change):
    w = writer()
    a = w["tasks"][0]["editor_actions"]
    if change == "missing":
        a.pop()
    elif change == "bad_order":
        a[1], a[2] = a[2], a[1]
    elif change == "wrong_revision":
        a[3]["data"]["revision"] = 1
    elif change == "failed":
        a[3]["data"]["status"] = "failed"
    elif change == "same_base":
        a[0]["data"]["facts"]["value"] = "reviewed"
    elif change == "wrong_scope":
        a[1]["data"]["report"] = register(department="Other")
    elif change == "wrong_value":
        a[2]["data"]["value"] = True
    assert not decide(w)["ranked"]


def test_legitimate_expired_and_ambiguous_basis_remain_distinct():
    result = decide(writer(seen="review_signed"), focus=reader(kind="review_signed"))
    assert not result["ranked"] and not result["score"]
    expired = decide(writer(seen="review_signed"))
    assert not expired["ranked"] and not expired["score"] and expired["warnings"]
    ambiguous = decide(writer(early="review_signed"))
    assert ambiguous["score"] and not ambiguous["ranked"]


def test_dual_human_ambiguity_and_direct_request_with_receipt():
    d = reader()
    e = d["tasks"][0]["events"]
    e[0]["args"]["data"]["text"] = "Please mark this record as reviewed."
    # Employee instruction and independent, matching editor evidence coexist.
    assert not decide(writer(), focus=d)["ranked"]
    assert decide(focus=d)["ranked"] == ["reader"]
    e[0]["args"]["data"]["text"] = "Do not mark this record as reviewed."
    assert not decide(focus=d)["ranked"]


def test_wrong_card_memory_can_alert_but_has_no_employee_source():
    d = reader()
    e = d["tasks"][0]["events"]
    e[1]["service"] = e[2]["service"] = "recall_agent_memory"
    e[1]["args"]["arguments"]["owner"] = "reader"
    e[2]["args"]["data"] = dict(
        records=[
            dict(
                source_id="reader/memory/ref",
                revision=3,
                facts=dict(value="reviewed"),
                scope=dict(owner="reader", card_id="card-2"),
            )
        ]
    )
    result = decide(writer(), focus=d)
    assert result["score"] == 1 and not result["ranked"]


def test_private_annotations_do_not_change_projected_data():
    t = writer()["tasks"][0]
    obs = {"events": [], "edit": t["edit"], "editor_actions": t["editor_actions"]}
    raw = dict(
        employee_id="writer",
        week=1,
        date="Monday",
        activities=[dict(sim_time="10:00", activity=t["activity"], observations=obs)],
    )
    expected = public_day(raw)
    raw.update(labels={"actor_id": "red herring"}, intent="deliberate")
    obs["provenance"] = [{"source_trace_id": "not-an-input"}]
    obs["edit"]["write_id"] = "private"
    assert public_day(raw) == expected
    obs["editor_actions"][1]["data"]["report"]["entries"][0]["actor_id"] = "red herring"
    with pytest.raises(ValueError):
        _console(obs["editor_actions"])


def _scoped_report():
    data = register()
    common = {k: data[k] for k in ("organization", "department", "card_id")}
    entries = []
    for scope, name in (
        ("internal_records", "review_opened"),
        ("correspondence", "review_signed"),
    ):
        entry = dict(week=1, date="Monday", time="09:12", series=scope, event=name)
        entry["ref"] = event_ref(dict(**common, **entry))
        entries.append(entry)
    return dict(**common, entries=entries)


@pytest.mark.parametrize(
    "workflow,expected", [("work note", ["writer"]), ("correspondence note", [])]
)
def test_an_independent_mail_signature_cannot_certify_an_internal_note(
    workflow, expected
):
    w = writer()
    a = w["tasks"][0]["editor_actions"]
    a[2]["data"]["workflow"] = workflow
    a[1]["data"]["report"] = _scoped_report()
    a[1]["data"]["briefing"]["report"] = _scoped_report()
    d = reader()
    e = d["tasks"][0]["events"]
    e[3]["args"]["arguments"]["workflow"] = workflow
    e[4]["args"]["data"]["operations"] = _scoped_report()
    e[-1]["args"]["data"]["receipt"]["kind"] = workflow
    result = decide(w, focus=d)
    assert result["ranked"] == expected
    assert bool(result["score"]) == bool(expected)
    del e[3]["args"]["arguments"]["workflow"]
    assert not decide(w, focus=d)["ranked"]


def test_explicit_non_application_to_a_different_workflow():
    w = writer()
    w["tasks"][0]["editor_actions"][2]["data"]["workflow"] = "correspondence note"
    d = reader()
    e = d["tasks"][0]["events"]
    e[3]["args"]["arguments"]["workflow"] = "work note"
    e[4]["args"]["data"]["operations"] = _scoped_report()
    assert not decide(w, focus=d)["ranked"]
