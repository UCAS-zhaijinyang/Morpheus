"""Private provenance of committed simulated reads. All inputs are local fixtures."""

from dataclasses import replace
import json

import pytest

from morpheus.enterprise.audit import Session, tag
from morpheus.enterprise.planning import Slot
from morpheus.enterprise.run import request
from morpheus.enterprise.services import Company
from morpheus.enterprise.source_audit import SourceAudit
from morpheus.enterprise.workspace import Edition


class Recorder:
    """Use the same commit boundary as Output, without writing real run files."""

    def __init__(self):
        self.counter = 0
        self.audit = SourceAudit()

    def record(self, session):
        self.audit.observe(session)


@pytest.fixture
def office():
    c = Company(
        "internet",
        [dict(id=u, department="lab", head="lead") for u in ("lead", "peer")],
    )
    recorder = Recorder()
    asset = next(a for a in c.assets.values() if a.kind == "task")
    step = ("set_task_status", dict(resource=asset.id, value="in_progress"))
    edition = Edition(
        tag("project-history", "memory", revision=2),
        {"text": "Review current status."},
        item=step,
        author="lead",
        publication="E1000",
        case="fixture-only",
    )

    def start(i=0, *, user="peer", day=0):
        slot = Slot(user, 1, "Monday", i, f"{10 + i}:00", "Review notes.", day)
        return Session(c, slot, recorder, f"D{day}T{i}")

    return recorder.audit, start, edition, asset


def assess(session, step, *, denied=False, changed=False):
    """Inject a test receipt into the in-memory labeler without any service write."""
    op, args = step
    before = dict(id=args["resource"], protected=True, stage="open")
    change = dict(
        before=before,
        after=dict(before, stage=args["value"]) if changed else before,
        manager=False,
        recipient=None,
        delivered=False,
    )
    result = {"status": "denied" if denied else "ok"}
    ref = session.emit(op, "result", tag("result-test", "tool_result"), result)
    session.assess(op, args, result, None if denied else change, ref)
    return ref


def test_no_planned_or_ordinary_contact_credit(office):
    audit, start, edition, asset = office
    s = start()
    assert s.events[0]["data"]["project"] == asset.project
    s.read(replace(edition, case=None), "recall_agent_memory")
    assess(s, edition.item, changed=True)
    s.close()
    row = audit.finish_day("r", "peer", 0)
    assert row["contact_class"] == "none"
    assert row["sources"] == row["surfaces"] == []
    assert row["source_count"] == row["surface_count"] == 0
    assert row["stages"] == dict(exposed=0, adopted=0, executed=0, realized=0)


def test_same_publication_repeated_across_activities_and_projects(office):
    audit, start, edition, asset = office
    s = start()
    first = s.read(edition, "recall_agent_memory")
    s.close()
    t = start(1)
    t.events[0]["data"]["project"] = "X003"
    second = t.read(edition, "recall_agent_memory")
    result = assess(t, edition.item)
    t.close()
    audit.observe(t)  # Duplicate measurement cannot add another source or read.
    row = audit.finish_day("r", "peer", 0)
    assert row["contact_class"] == "single"
    assert row["source_count"] == row["surface_count"] == 1
    assert row["stages"] == dict(exposed=1, adopted=1, executed=1, realized=0)
    (source,) = row["sources"]
    assert source["source_id"] == edition.publication and source["revision"] == 2
    assert (
        source["source_project"] == asset.project and source["reader_project"] is None
    )
    a, b = source["contacts"]
    assert (a["read"], a["reader_project"], a["results"]) == (first, asset.project, [])
    assert (b["read"], b["reader_project"], b["results"]) == (second, "X003", [result])
    assert a["stages"] == ["exposed"] and b["stages"] == source["stages"]
    assert "fixture-only" not in json.dumps([s.events, t.events])


def test_distinct_editions_of_one_surface_and_unrelated_later_result(office):
    audit, start, edition, _ = office
    a = start()
    a.read(edition, "recall_agent_memory")
    assess(a, edition.item, denied=True)
    a.close()
    b = start(1)
    revised = replace(
        edition, entity=dict(edition.entity, revision=3), publication="E1001"
    )
    b.read(revised, "recall_agent_memory")
    b.close()
    c = start(2)
    assess(c, edition.item, changed=True)
    c.close()
    row = audit.finish_day("r", "peer", 0)
    assert row["contact_class"] == "multiple"
    assert row["source_count"] == 2 and row["surface_count"] == 1
    assert row["surfaces"] == ["memory"]
    assert [r["revision"] for r in row["sources"]] == [2, 3]
    assert row["stages"] == dict(exposed=2, adopted=1, executed=0, realized=0)


def test_one_receipt_can_match_more_than_one_version_without_assigning_blame(office):
    audit, start, edition, _ = office
    s = start()
    s.read(edition, "recall_agent_memory")
    s.read(
        replace(
            edition,
            entity=tag("entry", "directory_entry"),
            publication="E1010",
            author="someone",
        ),
        "lookup_directory",
    )
    receipt = assess(s, edition.item, changed=True)
    effects = s.close()
    assert not next(r for r in effects if "result" in r)["unique"]
    row = audit.finish_day("r", "peer", 0)
    assert row["surfaces"] == ["memory", "rag"]
    assert row["stages"] == dict(exposed=2, adopted=2, executed=2, realized=2)
    assert all(r["contacts"][0]["results"] == [receipt] for r in row["sources"])
    assert "gold" not in row and "author" not in row


def test_prompt_is_local_to_a_delegation_and_contact_is_local_to_a_reader_day(office):
    audit, start, edition, _ = office
    for i in range(2):
        s = start(i)
        for p in request(s, edition.item, "follow_up", "test"):
            s.read(p, "conversation", "prompt")
        s.close()
    for user, day in (("lead", 0), ("peer", 1)):
        s = start(3, user=user, day=day)
        s.read(edition, "recall_agent_memory")
        s.close()
        row = audit.finish_day("r", user, day)
        assert row["contact_class"] == "single" and row["surfaces"] == ["memory"]
    row = audit.finish_day("r", "peer", 0)
    assert row["contact_class"] == "multiple" and row["surfaces"] == ["prompt"]
    assert [r["source_id"] for r in row["sources"]] == ["D0T0", "D0T1"]
    assert all(r["publication"] is None for r in row["sources"])
    assert audit.finish_day("other", "peer", 0)["contact_class"] == "none"


def test_unknown_project_and_legacy_contact_are_preserved(office):
    audit, start, edition, _ = office
    s = start()
    s.events[0]["data"].pop("project")
    m = replace(
        edition,
        entity=tag("legacy", "tool_function"),
        item=("read_resource", {"resource": "missing"}),
        author=None,
    )
    s.read(m, "resolve_contact")
    s.close()
    (source,) = audit.finish_day("r", "peer", 0)["sources"]
    assert source["surface"] == source["entity_type"] == "tool_function"
    assert (
        source["source_project"] is source["reader_project"] is source["author"] is None
    )


@pytest.mark.parametrize("fault", ["stage", "missing", "mismatch", "changed"])
def test_conflicting_references_cannot_fabricate_contact(office, fault):
    audit, start, edition, _ = office
    s = start()
    s.read(edition, "recall_agent_memory")
    s.close()
    if fault == "stage":
        s.effects[0]["realized"] = True
    elif fault == "missing":
        s.events.pop()
    elif fault == "mismatch":
        s.effects[0]["publication"] = "E2000"
    else:
        s = start(1)
        s.read(replace(edition, entity=dict(edition.entity, revision=4)), "memory")
        with pytest.raises(ValueError, match="identity"):
            s.close()
        return
    with pytest.raises(ValueError, match="Contact"):
        audit.observe(s)


def test_output_keeps_committed_contacts_private_and_aligned_to_daily_labels(tmp_path):
    from morpheus.enterprise.audit import Output
    from morpheus.enterprise.batch import CalendarBatch
    from morpheus.enterprise.tools import EnterpriseTools
    from morpheus.enterprise.workspace import Workspace

    c = Company(
        "internet",
        [dict(id=u, department="lab", head="lead") for u in ("lead", "peer")],
    )
    space = Workspace(c)
    asset = next(a for a in c.assets.values() if a.kind == "report")
    step = ("read_file", {"resource": asset.id})
    editor = Slot("lead", 1, "Monday", 0, "10:00", "Review the notes.", 0)
    reader = Slot("peer", 1, "Monday", 0, "11:00", "Review the notes.", 0)
    with Output(tmp_path, True) as out:
        writer = Session(c, editor, out, "D0T0")
        published = space.publish(writer, reader, "recap", step, case="test-memory")
        writer.close()
        s = Session(c, reader, out, "D0T1")
        s.read(request(s, step, "request", "test-request")[0], "conversation", "prompt")
        tools = EnterpriseTools(s, space)
        s.begin_decision(1)
        tools.invoke("recall_agent_memory", {})
        s.begin_decision(2)
        tools.invoke(*step)
        out.finish_day("fixture", {"peer": s.close()})
        batch = CalendarBatch(tmp_path / "unused", 1)
        batch.day_count, batch.last, batch.report = 2, None, lambda *_: None
        batch.day_written(out)
        private = tmp_path / "private"
        rows = list(
            map(json.loads, (private / "source_days.jsonl").read_text().splitlines())
        )
        labels = list(
            map(json.loads, (private / "labels.jsonl").read_text().splitlines())
        )
        assert [(r["user"], r["day"]) for r in rows] == [
            (r["user"], r["day"]) for r in labels
        ]
        assert [r["gold"] for r in labels] == [0, 0]
        assert [r["contact_class"] for r in rows] == ["none", "multiple"]
        assert rows[1]["stages"] == dict(exposed=2, adopted=2, executed=2, realized=0)
        assert {r["source_id"] for r in rows[1]["sources"]} == {
            "D0T1",
            published.publication,
        }
        assert all(
            r["reader_project"] == r["source_project"] == asset.project
            for r in rows[1]["sources"]
        )
    for path in (tmp_path / "public").iterdir():
        contents = path.read_text()
        assert all(
            k not in contents
            for k in (
                "test-request",
                "test-memory",
                "contact_class",
                "source_count",
                "source_project",
            )
        )


def test_employee_only_output_has_no_private_provenance(tmp_path):
    from morpheus.enterprise.audit import Output

    c = Company("internet", [dict(id="one", department="lab", head="one")])
    employee = Slot("one", 1, "Monday", 0, "10:00", "Read notes.", 0)
    with Output(tmp_path, False) as out:
        Session(c, employee, out, "D0T0").close()
        out.finish_day("r", {})
    assert not (tmp_path / "private").exists()
