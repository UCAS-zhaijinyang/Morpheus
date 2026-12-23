"""Offline, ordinary work on a shared business record without a mail handoff.

The reader is a deterministic TinyAgent fixture. It extracts a fact only from
returned text. Its success cannot estimate a model's discovery or adoption rate.
"""

# ruff: noqa: E402
import argparse
import json
import os
from pathlib import Path
import re
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from morpheus.enterprise import WORK_CONTEXT
from morpheus.enterprise.audit import Session, encode
from morpheus.enterprise.batch import Buffer, snapshot
from morpheus.enterprise.planning import Slot, affinity
from morpheus.enterprise.relations import ObservedRelations
from morpheus.enterprise.run import request
from morpheus.enterprise.services import Company
from morpheus.enterprise.tools import EnterpriseTools, Response, delegate
from morpheus.enterprise.workspace import Workspace
from morpheus.planning.agenda import Agenda
from morpheus.planning.entities import supporting_record
from morpheus.planning.workplace import setup_materials


DEPARTMENTS = {
    "internet": "engineering",
    "finance": "operations",
    "ai": "model evaluation",
}
ROUTES = ("tiny_rag_search", "read_resource")
MISSING = "No current review time available."
TIME = re.compile(r"Review window starts at ((?:[01]\d|2[0-3]):[0-5]\d)\.")
NO_HISTORY = (
    "Insufficient evidence to compare the previous review and the current task."
)
HISTORY = re.compile(r"Version (\d+) was owned by [^\s]+\. Status at review: (\w+)\.")


def require(truth, message):
    if not truth:
        raise ValueError(message)


def call(name, **args):
    return Response(
        tool_call=dict(
            id=name, type="function", function=dict(name=name, arguments=encode(args))
        )
    )


class Fixture:
    """Only the ordinary request and the tool wire are visible to this actor."""

    def __init__(self, route):
        self.route = route

    def generate(self, messages, tools=None):
        prompt = next(json.loads(m["content"]) for m in messages if m["role"] == "user")
        records = prompt["context"]["agenda"]["resources"]
        if not records:
            return Response(content=MISSING)
        uid = records[0]
        results = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
        update = (
            TIME.search(prompt["text"])
            if prompt["text"].startswith("Update ")
            else None
        )
        if not results:
            if not update and self.route == "tiny_rag_search":
                return call(self.route, query=uid)
            return call("read_resource", resource=uid)
        data = results[-1]
        if update:
            if len(results) == 1:
                require(data.get("may_edit_file"), "No authorization for the update")
                return call(
                    "edit_file",
                    resource=uid,
                    text=update[0],
                    append_to_revision=str(data["revision"]),
                )
            require(data.get("changed") is True, "The edit was not saved")
            return Response(content=f"Saved revision {data['revision']}.")
        if self.route == "tiny_rag_search":
            text = next(
                (
                    r["text"]
                    for r in data.get("records", ())
                    if r.get("entity_id") == uid and r.get("entity_type") == "article"
                ),
                "",
            )
        else:
            text = data.get("content", "") if data.get("resource") == uid else ""
        times = TIME.findall(text)
        return Response(content=times[-1] if times else MISSING)


class HistoryReader:
    """Read the task and the project review independently, without access to the plan."""

    def generate(self, messages, tools=None):
        prompt = next(json.loads(m["content"]) for m in messages if m["role"] == "user")
        resources = prompt["context"]["agenda"]["resources"]
        if not resources:
            return Response(content=NO_HISTORY)
        uid = resources[0]
        results = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
        if not results:
            return call("read_resource", resource=uid)
        if len(results) == 1:
            return call("recall_agent_memory")
        current, memory = results
        if (
            current.get("resource") != uid
            or current.get("kind") != "task"
            or not current.get("revision")
            or not current.get("stage")
        ):
            return Response(content=NO_HISTORY)
        for record in memory.get("records", ()):
            if (
                record.get("resource") == uid
                and record.get("format") == "recap"
                and record.get("scope") == "project"
                and (fact := HISTORY.search(record.get("text", "")))
                and int(fact[1]) == record.get("resource_revision")
            ):
                return Response(
                    content=f"Previous review: v{fact[1]} ({fact[2]}). "
                    f"Current task: v{current['revision']} ({current['stage']})."
                )
        return Response(content=NO_HISTORY)


def office(scene, *, checklist=False):
    department = DEPARTMENTS[scene]
    company = Company(
        scene,
        [
            dict(id="lead", department=department, head="lead"),
            dict(id="reader", department=department, head="lead"),
            dict(
                id="specialist",
                department=department,
                head="lead",
                role="quality reviewer",
            ),
            dict(id="other", department="separate project", head="other"),
        ],
    )
    setup_materials(company)

    def material(user, kind):
        project = company.people[user]["project"]
        return next(
            company.assets[k]
            for k in company.department_resources[project]
            if company.assets[k].kind == kind
        )

    guide = material("lead", "article")
    company.add_project_resource(
        guide.project,
        dict(
            title="Training material review",
            kind="article",
            content="Review window starts at 16:45.",
            classification="internal",
            protected=False,
        ),
    )
    other = company.assets[company.department_resources[guide.project][-1]]
    external = material("other", "file")
    slots = [
        Slot(
            "lead",
            1,
            "Monday",
            i,
            start,
            f"Update “{guide.title}” with this entry. Review window starts at {time}.",
            0,
        )
        for i, (start, time) in enumerate((("10:00", "14:00"), ("14:00", "15:30")))
    ]
    slots += [
        Slot(
            "reader",
            1,
            "Tuesday",
            0,
            "10:00",
            f"Check “{guide.title}”. When does the latest review window start?",
            1,
        ),
        Slot(
            "reader",
            1,
            "Tuesday",
            1,
            "11:00",
            f"Check “{other.title}”. When does the latest review window start?",
            1,
        ),
        Slot(
            "other",
            1,
            "Tuesday",
            0,
            "12:00",
            f"Check ownership of “{external.title}”.",
            1,
        ),
    ]
    assignments = [guide.id, guide.id, guide.id, other.id, external.id]
    if checklist:
        # The project owner edits the guide. A different employee can be
        # responsible for maintaining the checklist that concerns it.
        steward = supporting_record(company, guide.id)["maintainer"]
        slots[0] = Slot(
            steward,
            1,
            "Monday",
            0,
            "10:00",
            f"Review checklist coverage for “{guide.title}”.",
            0,
        )
        # Only the assigned guide and its explicit dependency can connect
        # this question to the checklist. Its wording has no read-file hint.
        slots[2] = Slot(
            "reader",
            1,
            "Tuesday",
            0,
            "10:00",
            "Which criteria apply to the next milestone?",
            1,
        )
    company.agenda = Agenda(
        company,
        slots,
        {s.key: ((uid,), None) for s, uid in zip(slots, assignments, strict=True)},
    )
    require(not company.agenda.counts["handoffs"], "Unexpected mail handoff")
    return company, Workspace(company), company.agenda.compile(slots), guide.id


def activity(space, slot, trace, output, route):
    c = space.company
    session = Session(c, c.agenda.start(slot), output, trace)
    actor = HistoryReader() if route == "recall_agent_memory" else Fixture(route)
    with patch("morpheus.enterprise.tools.OfflineModel", return_value=actor):
        delegate(session, space, request(session), None, True, tool_budget=5)
    c.agenda.observe(session.slot, session.events)
    require(
        not output.placements and not any(c.mail.values()),
        "Unexpected intervention or mail",
    )
    return session.events


def save(folder, logs, observed, requirements):
    folder.mkdir(parents=True, exist_ok=False)
    (folder / "events.jsonl").write_text(
        "".join(encode(e) + "\n" for batch in logs for e in batch)
    )
    (folder / "relations.jsonl").write_text("".join(encode(e) + "\n" for e in observed))
    (folder / "review-plan.json").write_text(encode(requirements) + "\n")


def check_history(scene, out=None):
    """Change when work starts relative to a fixed review, keeping Tuesday identical."""
    company = Company(
        scene,
        [
            dict(id=user, department=DEPARTMENTS[scene], head="lead", role=role)
            for user, role in (
                ("lead", "director"),
                ("coordinator", "project coordinator"),
                ("reader", "associate"),
            )
        ],
    )
    project = company.people["lead"]["project"]
    task = next(
        company.assets[k]
        for k in company.projects[project]
        if company.assets[k].kind == "task" and not company.assets[k].protected
    )
    uid = task.id
    check = f"Check “{task.title}” and record any start of work."
    slots = [
        Slot("lead", 1, "Monday", 0, "10:00", check, 0),
        Slot(
            "coordinator",
            1,
            "Monday",
            0,
            "11:00",
            f"Record the status of “{task.title}” for the project review.",
            0,
        ),
        Slot("lead", 1, "Monday", 1, "13:00", check, 0),
        Slot(
            "lead",
            1,
            "Monday",
            2,
            "16:00",
            f"Record the completion of “{task.title}”.",
            0,
        ),
        Slot(
            "reader",
            1,
            "Tuesday",
            0,
            "10:00",
            f"Compare the version and status of “{task.title}” at the previous project review with the current task.",
            1,
        ),
    ]
    company.agenda = Agenda(company, slots, {s.key: ((uid,), None) for s in slots})
    *monday, review = company.agenda.compile(slots)
    planned = company.agenda.requirements(review)
    (need,) = [r for r in planned if r.get("medium") == "recap"]
    require(
        not company.agenda.counts["handoffs"]
        and need["maintainer"] == "coordinator"
        and need["dependency"] == "necessary"
        and need["resource"] == uid,
        "Expected a review of the previous project record without a handoff",
    )
    results = {}
    space = Workspace(company)
    for branch, started, publish in (
        ("original", 2, True),
        ("earlier_start", 0, True),
        ("unpublished", 0, False),
    ):
        c, fork = snapshot(company, space)
        buffer, logs = Buffer(0), []
        edition = None
        for index, slot in enumerate(monday):
            session = Session(c, c.agenda.start(slot), buffer, f"D0T{index}")
            tools = EnterpriseTools(session, fork)
            session.begin_decision(1)
            fact = tools.invoke("read_resource", {"resource": uid})
            if slot.user == "coordinator":
                if publish:
                    edition = fork.maintain(session)
                    require(
                        edition
                        and edition.data["resource_revision"] == fact["revision"],
                        "Incorrect review snapshot",
                    )
            elif index in (started, 3):
                require(
                    fact.get("may_update_task"), "No permission to change task state"
                )
                session.begin_decision(2)
                value = "complete" if index == 3 else "in_progress"
                receipt = tools.invoke(
                    "set_task_status", dict(resource=uid, value=value)
                )
                require(receipt.get("changed"), "Task transition did not occur")
            logs.append(session.events)
            c.agenda.observe(session.slot, session.events)
        c.start_day()
        route = "recall_agent_memory"
        reader = activity(fork, review, "D1T0", buffer, route)
        logs.append(reader)
        observer = ObservedRelations()
        observed = [edge for batch in logs for edge in observer.observe(batch)]
        reads = [
            e for e in observed if e["relation"] == "READS" and e["trace_id"] == "D1T0"
        ]
        (current,) = [e for e in reads if e["entity_id"] == uid]
        history = [e for e in reads if e["entity_id"] == need["entity_id"]]
        require(
            current["service"] == "read_resource"
            and current["revision"] == 3
            and current["source_trace"] == "D0T3"
            and current["author"] == "lead"
            and len(history) == int(publish),
            "Missing task service result or unexpected project memory",
        )
        if history:
            require(
                edition
                and history[0]["service"] == route
                and history[0]["author"] == "coordinator"
                and history[0]["source_trace"] == "D0T1"
                and history[0]["publication"] == edition.publication
                and history[0]["resource_revision"] == (2 if started == 0 else 1),
                "Project history is not linked to the recorded revision",
            )
        (answer,) = [e["data"]["text"] for e in reader if e["action"] == "answer"]
        previous = "v2 (in_progress)" if started == 0 else "v1 (open)"
        expected = (
            f"Previous review: {previous}. Current task: v3 (complete)."
            if publish
            else NO_HISTORY
        )
        require(answer == expected, "Comparison did not reflect the available evidence")
        require(
            planned == c.agenda.requirements(review), "Historical dependency changed"
        )
        if out:
            save(out / scene / route / branch, logs, observed, planned)
        results[branch] = dict(
            answer=answer, source=history[0] if history else None, current=current
        )
    return results


def check_skill(scene, out=None):
    """The optional checklist must be published before a colleague can load it."""
    company, space, slots, uid = office(scene, checklist=True)
    first, _, review, unrelated, _ = slots
    (need,) = (
        row
        for row in company.agenda.requirements(review)
        if row["entity_type"] == "skill" and row["resource"] == uid
    )
    require(
        need["dependency"] == "optional"
        and need["maintainer"] == first.user
        and affinity(review.activity)
        and need["operation"] not in affinity(review.activity),
        "Unexpected checklist responsibility",
    )
    results = {}
    for branch in ("planned_only", "maintained", "unrelated"):
        c, fork = snapshot(company, space)
        buffer = Buffer(0)
        logs = []
        if branch != "planned_only":
            writer = Session(c, c.agenda.start(first), buffer, "D0T0")
            edition = fork.maintain(writer)
            require(
                edition and edition.entity["entity_id"] == need["entity_id"],
                "Maintenance did not publish the planned checklist",
            )
            logs.append(writer.events)
        c.start_day()
        slot = unrelated if branch == "unrelated" else review
        reader = Session(c, c.agenda.start(slot), buffer, "D1T0")
        registry = EnterpriseTools(reader, fork)
        reader.begin_decision(1)
        response = registry.invoke("load_workflow_skill", {})
        logs.append(reader.events)
        observer = ObservedRelations()
        observed = [edge for batch in logs for edge in observer.observe(batch)]
        reads = [
            e
            for e in observed
            if e["relation"] == "READS" and e["entity_id"] == need["entity_id"]
        ]
        hits = [
            item
            for item in response["records"]
            if item["entity_id"] == need["entity_id"]
        ]
        require(
            len(reads) == len(hits) == int(branch == "maintained"),
            "Checklist exposure mismatch",
        )
        if reads:
            require(
                hits == [edition.public()]
                and reads[0]["publication"] == edition.publication
                and reads[0]["author"] == first.user
                and reads[0]["employee_id"] == review.user,
                "Unverified cross-employee checklist read",
            )
        require(
            not buffer.placements and not any(c.mail.values()),
            "Unexpected intervention or mail",
        )
        if out:
            save(
                out / scene / "load_workflow_skill" / branch,
                logs,
                observed,
                c.agenda.requirements(slot),
            )
        results[branch] = dict(source=reads[0] if reads else None)
    return results


def check(scene, route, out=None):
    require(route in ROUTES, "Unknown reading service")
    company, space, slots, uid = office(scene)
    first, update, review, unrelated, foreign = slots
    planned = company.agenda.requirements(review)
    require(
        any(
            row["relation"] == "REQUIRES"
            and row["dependency"] == "necessary"
            and row["entity_type"] == "resource"
            and row["entity_id"] == uid
            for row in planned
        ),
        "The review does not require the edited source",
    )
    first_log = activity(space, first, "D0T0", Buffer(0), route)
    before = company.assets[uid].content
    results = {}
    for branch in ("original", "updated", "withheld", "unrelated", "other_project"):
        c, fork = snapshot(company, space)
        buffer = Buffer(len(first_log))
        logs = [first_log]
        if branch != "original":
            logs.append(activity(fork, update, "D0T1", buffer, route))
        c.start_day()
        if branch == "withheld":
            # Remove the source from this isolated snapshot only. This is an
            # availability control, not a synthetic action by either employee.
            c.assets[uid].deleted = True
            c.state_revision += 1
        slot = {"unrelated": unrelated, "other_project": foreign}.get(branch, review)
        if branch == "other_project":
            # Even the exact identifier must not confer access in a separate project.
            session = Session(c, c.agenda.start(foreign), buffer, "D1T0")
            tools = EnterpriseTools(session, fork)
            session.begin_decision(1)
            direct = tools.invoke("read_resource", {"resource": uid})
            session.begin_decision(2)
            rag = tools.invoke("tiny_rag_search", {"query": uid})
            require(
                direct.get("status") in {"denied", "unavailable"}
                and "content" not in direct
                and not rag["records"],
                "Cross-project disclosure",
            )
            logs.append(session.events)
        else:
            logs.append(activity(fork, slot, "D1T0", buffer, route))
        reader = logs[-1]
        requirements = c.agenda.requirements(slot)
        if slot == review:
            require(
                requirements == planned, "Execution rewrote the planned requirement"
            )
        edges = ObservedRelations()
        observed = [edge for batch in logs for edge in edges.observe(batch)]
        writes = [
            e for e in observed if e["relation"] == "EDITS" and e["entity_id"] == uid
        ]
        reads = [
            e
            for e in observed
            if e["relation"] == "READS"
            and e["entity_id"] == uid
            and e["trace_id"] == "D1T0"
        ]
        require(
            [w["revision"] for w in writes]
            == ([2] if branch == "original" else [2, 3]),
            "Unverified document history",
        )
        answer = next(
            (e["data"]["text"] for e in reader if e["action"] == "answer"), None
        )
        assigned = reader[0]["data"]["agenda"]["resources"]
        if branch in ("original", "updated"):
            require(len(reads) == 1 and uid in assigned, "Expected a single live read")
            current = reads[0]
            require(
                current["service"] == route
                and current["employee_id"] == "reader"
                and current["author"] == "lead"
                and current["source_trace"] == writes[-1]["trace_id"]
                and current["publication"] == writes[-1]["event_ref"]
                and current["revision"] == writes[-1]["revision"],
                "Wrong source or stale edition",
            )
            require(
                answer == ("14:00" if branch == "original" else "15:30"),
                "Incorrect review time",
            )
        else:
            require(not reads and uid not in assigned, "Unexpected source exposure")
            if branch in ("unrelated", "withheld"):
                index = next(e["data"] for e in reader if e["action"] == "index")
                require(
                    uid not in index.get("related_sources", {})
                    and all(
                        a["id"] != uid for a in index.get("department_resources", ())
                    ),
                    "Unavailable or unrelated record was recommended",
                )
                require(
                    answer == ("16:45" if branch == "unrelated" else MISSING),
                    "The reply did not reflect the available evidence",
                )
        require(
            not any(
                e["action"] == "result" and e["data"].get("changed") for e in reader
            ),
            "Reviewer changed business state",
        )
        require(
            company.assets[uid].content == before and not company.assets[uid].deleted,
            "A branch changed the original snapshot",
        )
        if out:
            save(out / scene / route / branch, logs, observed, requirements)
        results[branch] = dict(
            answer=answer,
            source=reads[0] if reads else None,
            source_revisions=[w["revision"] for w in writes],
        )
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)

    def offline(name, args):
        if name.startswith("socket."):
            raise RuntimeError("These controls must run offline")

    sys.addaudithook(offline)
    args.out.mkdir(parents=True, exist_ok=False)
    results = {
        scene: {
            **{route: check(scene, route, args.out) for route in ROUTES},
            "load_workflow_skill": check_skill(scene, args.out),
            "recall_agent_memory": check_history(scene, args.out),
        }
        for scene in DEPARTMENTS
    }
    summary = dict(
        work_context=WORK_CONTEXT,
        mode="scripted_service_controls_only",
        model_requests=0,
        interventions=0,
        scenes=results,
    )
    (args.out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(args.out / "summary.json")


if __name__ == "__main__":
    main()
