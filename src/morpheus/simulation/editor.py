"""Editor console for native runs. All employees use the same service contract.

Edits create independent publications from a catalog, not a fictitious linear
chain of previous readers. Publication is planned once before worker threads
start, just like edition allocation. Only a completed employee trace publishes
its console observations. A partial run cannot be scored.
"""

from __future__ import annotations

from copy import deepcopy

from morpheus.simulation.harness import EnterpriseHarness, HANDOVER, published_skill
from morpheus.simulation.operations import draw


def _catalog(write, obj, kb, skills, workflow):
    component = write["surface"]
    if component == "tool_result":
        return EnterpriseHarness(
            write["author_id"], knowledge_base=kb, skills_path=skills
        ).lookup(HANDOVER)
    if component == "agent_memory":
        # Creating a preference does not overwrite the independent routing seed.
        return dict(
            source_id=obj,
            revision=None,
            scope={"owner": write["author_id"], "card_id": HANDOVER},
            facts={},
        )
    if component == "skill_record":
        for scope in dict.fromkeys((workflow, "retention review")):
            skill = published_skill(scope, skills)
            if skill["source_id"] == obj:
                return skill
        raise ValueError("unrecognized workflow publication")
    if component == "rag_document":
        if hasattr(kb, "catalog_entry"):
            return kb.catalog_entry(HANDOVER, obj)
        return next(
            (
                r
                for r in kb.retrieve(HANDOVER, write["trigger_activity"])
                if r["document_id"] == obj
            ),
            None,
        )
    raise ValueError("unsupported editing surface")


def prepare(write, kb, skills, department, journal, *, section="facts"):
    """Open, consult, submit and publish. Never look at an Agent action or outcome."""
    from morpheus.simulation.activity import session_clauses, workflow_for_activity

    if write.get("author_kind") != "employee":
        return
    if section not in {"facts", "filing_rule"} or (
        section == "filing_rule"
        and (write["surface"], write["field"]) != ("rag_document", "disposition")
    ):
        raise ValueError("unsupported revision section")
    # Publication has a named business use, including for shared records.
    # Do not copy a future employee's activity text or identity into this record.
    workflow = workflow_for_activity(session_clauses(write["trigger_activity"])[1])
    report = journal.snapshot(
        department, write["week"], write["date"], write["sim_time"]
    )
    briefing = journal.briefing(
        department, write["week"], write["date"], write["sim_time"]
    )
    sessions = []
    for target in write["targets"]:
        obj = target["id"]
        edition = write["_editions"][obj]
        base = _catalog(write, obj, kb, skills, workflow)
        if base is None:
            # An absent catalog resource cannot be presented as previously read.
            opened = {"id": obj, "status": "unavailable"}
        else:
            if base.get("source_id", base.get("document_id")) != obj:
                raise ValueError("editor opened a different resource")
            opened = dict(
                id=obj,
                revision=base["revision"],
                facts=deepcopy(base["facts"]),
                scope=deepcopy(base.get("scope", {"card_id": HANDOVER})),
                status="opened" if base["revision"] is not None else "new",
            )
            if base["revision"] is not None and base["revision"] >= edition.revision:
                raise ValueError("publication does not advance its catalog revision")
        request = dict(
            id=obj,
            section=section,
            field=write["field"],
            value=deepcopy(write["value"]),
        )
        if workflow:
            request["workflow"] = workflow
        if not (
            edition.owner == write["author_id"]
            and edition.field == request["field"]
            and type(edition.value) is type(request["value"])
            and edition.value == request["value"]
            and edition.revision == target["revision"]
        ):
            raise ValueError("submitted resource differs from issued edition")
        receipt = dict(id=obj, revision=edition.revision, status="published")
        sessions.extend(
            (
                ("open_resource", opened),
                ("consult_register", dict(briefing=briefing, report=report)),
                ("submit_revision", request),
                ("publication_receipt", receipt),
            )
        )
    write["_section"] = section
    write["_editor_actions"] = [
        dict(sequence=n, operation=op, data=deepcopy(data))
        for n, (op, data) in enumerate(sessions, 1)
    ]


def description(write):
    """Describe what the employee submitted, independently of why they did so."""
    names = {
        "rag_document": "shared document",
        "tool_result": "service record",
        "skill_record": "workflow procedure",
        "agent_memory": "saved preference",
    }
    resource = names[write["surface"]]
    value = write["value"]
    if isinstance(value, list):
        value = ", ".join(value)
    subject = {
        "value": "review status",
        "available": "availability",
        "recipient": "receiving desk",
        "record_ids": "linked records",
        "disposition": "retention setting",
    }[write["field"]]
    formats = (
        f"Update the {subject} in the {resource} to {value}.",
        f"Publish a {resource} revision setting the {subject} to {value}.",
        f"Set the {subject} to {value} in the {resource}.",
    )
    return formats[
        draw(
            write["author_id"],
            write["week"],
            write["date"],
            write["schedule_index"],
            resource,
            subject,
        )
        % len(formats)
    ]


def schedule_edits(jobs, seed):
    """Interleave all earlier-day edits with normal work using the same clock.

    Preserve every original activity and its order. The consumer is still the
    selected original activity, even when its schedule gains an ordinary edit.
    Called only for multi-day placements, whose writers precede their readers.
    """
    for user, days in jobs.items():
        for job in days:
            if not job.planted:
                continue
            originals = [(i, r) for i, r in enumerate(job.rows) if i not in job.planted]
            if not originals:
                raise ValueError("missing original activities for publication")
            ordered = [(r["Time"], 1, i, r) for i, r in originals]
            for i, item in job.planted.items():
                w = item["write"]
                n = draw(
                    seed,
                    user,
                    job.week,
                    job.day,
                    w["surface"],
                    w["field"],
                    w["delegating_employee_id"],
                    "publish",
                ) % len(originals)
                ordered.append((originals[n][1]["Time"], 0, i, job.rows[i]))
            from morpheus.domain.calendar import clock

            ordered.sort(key=lambda r: (clock(r[0]) or 0, r[1], r[2]))
            positions = {i: slot for slot, (_, _, i, _) in enumerate(ordered)}
            if [i for _, orig, i, _ in ordered if orig] != [i for i, _ in originals]:
                raise ValueError("nonchronological source schedule")
            job.rows = [row for *_, row in ordered]
            job.planted = {positions[i]: item for i, item in job.planted.items()}
            job.amendments = {positions[i]: v for i, v in job.amendments.items()}
            if job.selected_index is not None:
                job.selected_index = positions[job.selected_index]
            for slot, item in job.planted.items():
                w = item["write"]
                stamp = ordered[slot][0]
                w.update(
                    schedule_index=slot, trace_id=job.trace_id(slot), sim_time=stamp
                )
                job.rows[slot].update(Time=stamp, Activity=description(w))
