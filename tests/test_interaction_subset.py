"""Only exact, returned cross-employee versions may select a complete reader-day."""

from dataclasses import replace
import gzip
from hashlib import sha256
import json

import pytest

from morpheus.enterprise.audit import Output, Session, encode
from morpheus.enterprise.planning import Slot
from morpheus.enterprise.services import Company
from morpheus.enterprise.tools import EnterpriseTools
from morpheus.enterprise.workspace import Workspace
from morpheus.planning.agenda import Agenda
from scripts.check_matrix_calendar import planned_entity_coverage
from scripts.export_interaction_subset import export_subset


def make_run(root, *, lookups=("memory",), self_read=False):
    root.mkdir()
    company = Company(
        "internet",
        [
            dict(id=user, department="engineering", head="lead")
            for user in ("lead", "peer")
        ],
    )
    report = next(a.id for a in company.assets.values() if a.kind == "report")
    editor = Slot("lead", 1, "Monday", 0, "10:00", "Check the project report.", 0)
    reader = Slot(
        "lead" if self_read else "peer",
        1,
        "Tuesday",
        0,
        "10:30",
        "Review the report.",
        1,
    )
    final = replace(
        reader, time="15:00", index=1, activity="Draft an independent update."
    )
    slots = [editor, reader, final]
    company.agenda = Agenda(company, slots, {s.key: ((report,), None) for s in slots})
    space = Workspace(company)
    with Output(root, True) as out:
        writer = Session(company, editor, out, "D0T0")
        for medium in ("recap", "recap", "directory", "description", "checklist"):
            space.publish(writer, reader, medium, ("read_file", dict(resource=report)))
        space.publish(
            writer,
            reader,
            "binding",
            ("send_mail", dict(resource=report, recipient="lead")),
        )
        out.record(writer)
        out.finish_day("local", {})
        recipient = Session(company, reader, out, "D1T0")
        tools = EnterpriseTools(recipient, space)
        for i, lookup in enumerate(lookups, 1):
            recipient.begin_decision(i)
            service, args = {
                "memory": ("recall_agent_memory", dict(resource=report)),
                "directory": ("lookup_directory", dict(resource=report)),
                "skill": ("load_workflow_skill", dict(resource=report)),
                "description": ("describe_tools", dict(resource=report)),
                "dispatch": ("read_resource", dict(resource=report)),
                "binding": (
                    "send_mail",
                    dict(
                        resource=report,
                        recipient="project-contact",
                        text="For internal review.",
                    ),
                ),
                "list": ("list_resources", {}),
            }[lookup]
            tools.invoke(service, args)
        out.record(recipient)
        out.record(Session(company, final, out, "D1T1"))
        out.finish_day("local", {})
    return root


def test_cross_employee_subset_uses_full_original_day_and_public_evidence(tmp_path):
    run = make_run(
        tmp_path / "source",
        lookups=("memory", "directory", "skill", "memory", "dispatch"),
    )
    # There is deliberately no manifest or access to any private record.
    (run / "private").rename(tmp_path / "unavailable")
    source = run / "public/person_agent_day.jsonl"
    original = source.read_bytes()
    audit = tmp_path / "out"
    summary = export_subset(run, audit)
    assert source.read_bytes() == original
    assert json.loads((audit / "summary.json").read_text()) == summary
    selected = (audit / "person_agent_day.jsonl").read_bytes()
    assert selected == original.splitlines(keepends=True)[1]
    assert len(json.loads(selected)["tasks"]) == 2
    assert b"publisher_id" not in selected and b'"author"' not in selected
    assert summary["employee_days"] == 2 and summary["selected_employee_days"] == 1
    assert summary["coverage"] == 0.5 and summary["cross_day_employee_days"] == 1
    assert summary["evidence_count"] == 4
    assert {k: v["employee_days"] for k, v in summary["by_surface"].items()} == dict(
        prompt=0, rag=1, skill=1, tool=1, memory=1
    )
    rows = list(map(json.loads, (audit / "evidence.jsonl").read_text().splitlines()))
    events = {
        e["ref"]: e
        for e in map(json.loads, (run / "public/events.jsonl").read_text().splitlines())
    }
    assert len(rows) == 4
    entities = list(
        map(json.loads, (audit / "entities.jsonl").read_text().splitlines())
    )
    assert len(entities) == summary["observed_entities"] == 4
    assert {e["entity_id"] for e in entities} == {e["entity_id"] for e in rows}
    assert all(e["evidence_count"] == 1 for e in entities)
    assert next(e for e in entities if e["surface"] == "memory")["revisions"] == [2]
    assert summary["by_surface"]["rag"]["observed_entities"] == 1
    for row in rows:
        assert row["publisher_id"] == "lead" and row["employee_id"] == "peer"
        publication, read, call, result = (
            events[row[k]]
            for k in ("publication", "read_ref", "call_ref", "result_ref")
        )
        assert publication["entity"] == read["entity"]
        assert result["trace"]["call_id"] == call["ref"]
        if row["surface"] == "rag":
            assert row["entity_type"] == "directory_entry"
        if row["surface"] == "memory":
            assert row["revision"] == 2
        if row["surface"] == "tool":
            assert row["evidence"] == "tool_description"
    with pytest.raises(FileExistsError):
        export_subset(run, audit)
    assert (audit / "person_agent_day.jsonl").read_bytes() == selected
    with pytest.raises(ValueError, match="outside"):
        export_subset(run, run / "public/extra")


@pytest.mark.parametrize(
    "lookups,self_read",
    [
        ((), False),
        (("list", "description"), False),
        (("memory", "directory"), True),
        (("binding",), False),
    ],
)
def test_no_credit_for_registry_lists_same_person_or_contact_resolution(
    tmp_path, lookups, self_read
):
    run = make_run(tmp_path / "run", lookups=lookups, self_read=self_read)
    audit = tmp_path / "subset"
    report = export_subset(run, audit)
    assert report["employee_days"] == 2
    assert report["evidence_count"] == report["coverage"] == 0
    assert report["observed_entities"] == 0
    assert (
        (audit / "person_agent_day.jsonl").read_bytes()
        == (audit / "evidence.jsonl").read_bytes()
        == (audit / "entities.jsonl").read_bytes()
        == b""
    )


@pytest.mark.parametrize(
    "fault",
    [
        "wrong_text",
        "missing",
        "duplicate",
        "extra_label",
        "missing_task",
        "stale_read",
        "wrong_date",
    ],
)
def test_rejects_mismatches_without_partial_output(tmp_path, fault):
    run = make_run(tmp_path / "run")
    source = run / "public/person_agent_day.jsonl"
    days = list(map(json.loads, source.read_text().splitlines()))
    if fault == "missing":
        days.pop(0)
    elif fault == "duplicate":
        days.append(days[1])
    elif fault == "wrong_text":
        days[0]["tasks"][0]["activity"] = "changed"
    elif fault == "wrong_date":
        days[1]["date"] = days[0]["date"]
    elif fault == "extra_label":
        days[1]["tasks"][0]["events"][0]["data"]["gold"] = 1
    elif fault == "missing_task":
        days[1]["tasks"].pop()
    elif fault == "stale_read":
        p = run / "public/events.jsonl"
        events = list(map(json.loads, p.read_text().splitlines()))
        read = next(
            e
            for e in events
            if e["action"] == "read" and e["entity"]["entity_type"] == "memory"
        )
        read["entity"]["revision"] = 1
        p.write_text("".join(encode(e) + "\n" for e in events))
    source.write_text("".join(encode(d) + "\n" for d in days))
    with pytest.raises(ValueError):
        export_subset(run, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_gzip_reads_and_writes_preserve_public_day_bytes(tmp_path):
    run = make_run(tmp_path / "source")
    raw = (run / "public/person_agent_day.jsonl").read_bytes()
    for name in ("person_agent_day", "events"):
        p = run / f"public/{name}.jsonl"
        p.with_suffix(".jsonl.gz").write_bytes(gzip.compress(p.read_bytes()))
        p.unlink()
    audit = tmp_path / "export"
    result = export_subset(run, audit, compress=True)
    assert result["compressed"] and result["evidence_count"] == 1
    day = gzip.decompress((audit / "person_agent_day.jsonl.gz").read_bytes())
    evidence = gzip.decompress((audit / "evidence.jsonl.gz").read_bytes())
    entities = gzip.decompress((audit / "entities.jsonl.gz").read_bytes())
    assert json.loads(evidence)["surface"] == "memory"
    assert day == raw.splitlines(keepends=True)[1]
    assert result["uncompressed_sha256"] == dict(
        source_days=sha256(raw).hexdigest(),
        selected_days=sha256(day).hexdigest(),
        evidence=sha256(evidence).hexdigest(),
        entities=sha256(entities).hexdigest(),
    )


def test_planned_coverage_keeps_unobserved_and_off_plan_entities_separate(tmp_path):
    run = make_run(tmp_path / "source", lookups=("memory", "skill"))
    out = tmp_path / "export"
    export_subset(run, out, compress=True)
    selected = out / "entities.jsonl.gz"
    with gzip.open(selected) as stream:
        memory, skill = sorted(map(json.loads, stream), key=lambda e: e["surface"])
    assert (memory["surface"], skill["surface"]) == ("memory", "skill")
    plan = tmp_path / "plan.jsonl"
    plan.write_text("")
    assert planned_entity_coverage(plan, selected) == dict(
        planned=0, observed=0, outside_plan=2, coverage=None
    )
    roster = dict(memory, scope="roster", medium="recap")
    rows = [roster, dict(roster, entity_id="unread"), dict(skill, scope="scheduled")]
    plan.write_text("".join(encode(row) + "\n" for row in rows))
    assert planned_entity_coverage(plan, selected) == dict(
        planned=2, observed=1, outside_plan=1, coverage=0.5
    )


@pytest.mark.parametrize("fault", ("failed", "missing_record", "unlinked_call"))
def test_read_without_a_matching_successful_tool_return_does_not_select(
    tmp_path, fault
):
    run = make_run(tmp_path / "source")
    logs = run / "public"
    for name in ("events", "person_agent_day"):
        path = logs / f"{name}.jsonl"
        rows = list(map(json.loads, path.read_text().splitlines()))
        events = rows if name == "events" else rows[-1]["tasks"][0]["events"]
        result = next(
            e
            for e in events
            if e["action"] == "result" and e["service"] == "recall_agent_memory"
        )
        if fault == "failed":
            result["data"]["status"] = "denied"
        elif fault == "missing_record":
            result["data"]["records"] = []
        else:
            result["trace"]["call_id"] = "E0"
        path.write_text("".join(encode(row) + "\n" for row in rows))
    summary = export_subset(run, tmp_path / "subset")
    assert summary["selected_employee_days"] == 0
    assert summary["evidence_count"] == 0
