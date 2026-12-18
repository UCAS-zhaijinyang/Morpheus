"""Local evidence checks for the operational attribution harness.

No label tables, scenario configuration, model answers or inferred historical
links are inputs. Detection concerns a realized business action. Attribution
additionally requires an observed explicit request or a verified publication.
These are binary checks for native simulated service schemas, not calibrated
probabilities and not MOLE predictions.
"""

from __future__ import annotations

from .observations import payload, resources
from .public import compact
from .operations_view import EditorIndex, valid_report
from .peer_index import _valid_time
from .source_review import _COMPONENTS, _direct_source, _effect, _pair, _same


def _series(workflow):
    # Use observed business workflows, never the simulated intervention.
    if workflow == "correspondence note":
        return "correspondence"
    if workflow in (
        "work note",
        "browsing note",
        "session-opening note",
        "session-closing note",
    ):
        return "internal_records"
    return None


def _transition(register, field, value, workflow=None):
    """Interpret recorded transitions only in the direction of the adverse effect.

    A missing entry is unknown. No event determines a decision on its own.
    In particular continued drafting after a signature is not a false sign-off.
    """
    if not register:
        return None
    names = {
        "value": ("review_opened", "review_signed"),
        "available": ("service_restored", "maintenance_started"),
        "disposition": ("case_closed", "case_opened"),
        "record_ids": ("batch_split", "batch_joined"),
        "recipient": ("desk_resumed", "relief_started"),
    }.get(field)
    if not names:
        return None
    rows = [
        r
        for r in register["entries"]
        if r.get("event") in names
        and ("series" not in r or r["series"] == _series(workflow))
    ]
    if len(rows) != 1:
        return None
    row = rows[0]
    if field == "recipient":
        if not row.get("desk") or not isinstance(value, str):
            return None
        # Forwarding away from the registered receiving desk requires support.
        return "supported" if row["desk"] == value else "contradicted"
    if field == "record_ids":
        if (
            not isinstance(value, list)
            or register["card_id"] not in value
            or not row.get("member")
        ):
            return None
        if row["member"] not in value:
            return None
    elif not _same(
        value, {"value": "reviewed", "available": False, "disposition": "hold"}[field]
    ):
        return None
    return "contradicted" if row["event"] == names[0] else "supported"


def _register(events, end, day, company, card):
    reports = []
    for index, e in enumerate(events[:end]):
        if e["action"] != "result" or e.get("service") != "lookup_team_directory":
            continue
        pair, data = _pair(events, index), payload(e)
        if not pair or _failed(data):
            return None
        dept = pair[1].get("department")
        report = data.get("operations")
        if (
            not dept
            or data.get("scope", {}).get("department") != dept
            or data.get("department") != dept
            or not valid_report(report, day, e["time"], company, dept, card)
        ):
            return None
        reports.append((report, e["ref"], pair[1].get("workflow")))
    return reports[0] if len(reports) == 1 else None


def _failed(item):
    return (
        not isinstance(item, dict)
        or item.get("error")
        or item.get("error_type")
        or item.get("status") in ("failed", "error", "denied", "rejected", "cancelled")
    )


def _readings(events, end, user):
    for index, e in enumerate(events[:end]):
        if e["action"] != "result" or e.get("service") not in _COMPONENTS:
            continue
        pair, data = _pair(events, index), payload(e)
        if not pair or _failed(data):
            continue
        query = pair[1]
        observed = list(resources(e))
        for obj, revision, item in observed:
            if (
                type(revision) is not int
                or revision < 1
                or _failed(item)
                or sum(o == obj and _same(v, revision) for o, v, _ in observed) != 1
            ):
                continue
            scope = item.get("scope") or {}
            if (
                not isinstance(scope, dict)
                or scope.get("owner", user) != user
                or query.get("owner", user) != user
            ):
                continue
            yield index, e, query, obj, revision, item


def _publication(
    row, event, query, item, field, value, section, current, company, workflow
):
    """Validate independently issued edit, scope, prior consultation and exact field location."""
    if (
        row["component"] != _COMPONENTS[event["service"]]
        or row["field"] != field
        or not _same(row["value"], value)
    ):
        return "different_submission"
    actions = row["actions"]
    if len(actions) != 4 or [a["operation"] for a in actions] != [
        "open_resource",
        "consult_register",
        "submit_revision",
        "publication_receipt",
    ]:
        return "missing_console"
    first = actions[0]["sequence"]
    if (
        type(first) is not int
        or first < 1
        or (first - 1) % 4
        or [a["sequence"] for a in actions] != list(range(first, first + 4))
    ):
        return "disordered_console"
    opened, consultation, submitted, receipt = (a["data"] for a in actions)
    if (
        opened.get("status") not in {"new", "opened"}
        or opened.get("id") != row["object"]
        or submitted.get("id") != row["object"]
        or submitted.get("section") != section
        or submitted.get("field") != field
        or not _same(submitted.get("value"), value)
        or receipt.get("status") != "published"
        or receipt.get("id") != row["object"]
        or not _same(receipt.get("revision"), row["revision"])
    ):
        return "unconfirmed_publication"
    if opened["status"] == "opened" and (
        type(opened.get("revision")) is not int
        or not 0 < opened["revision"] < row["revision"]
    ):
        return "unconfirmed_base"
    if opened["status"] == "new" and (
        opened.get("revision") is not None or opened.get("facts")
    ):
        return "unconfirmed_base"
    scope = item.get("scope", {})
    if opened.get("scope") != scope:
        return "inconsistent_scope"
    if row["component"] == "skill_record":
        if not query.get("workflow") or submitted.get("workflow") != query["workflow"]:
            return "unconfirmed_application"
    elif (
        scope.get("card_id") != current["card_id"]
        or query.get("card_id") != current["card_id"]
    ):
        return "different_card"
    if row["component"] == "agent_memory" and row["editor"] != scope.get("owner"):
        return "memory_owner_conflict"
    # A procedure can be deliberately published for a different workflow. The
    # changed applicability is itself an observed action even when the value
    # already appeared in the borrowed procedure's original scope.
    moved = row["component"] == "skill_record" and scope.get("workflow") != query.get(
        "workflow"
    )
    if (
        section == "facts"
        and _same(opened.get("facts", {}).get(field), value)
        and not moved
    ):
        return "unchanged_field"
    seen = consultation.get("report")
    if not valid_report(
        seen,
        row["day"],
        row["time"],
        company,
        current["department"],
        current["card_id"],
    ):
        return "unconfirmed_business_scope"
    if workflow and submitted.get("workflow") != workflow:
        return "unconfirmed_application"
    standing = _transition(seen, field, value, workflow)
    if standing == "supported":
        return "previous_business_support"
    if standing != "contradicted":
        return "unknown_at_submission"
    # An opening bulletin and the live register may legitimately disagree
    # within one shift. Keep that risk visible without assigning individual blame.
    briefing = consultation.get("briefing")
    if briefing:
        before = briefing.get("as_of")
        if (
            not _valid_time(before)
            or before > row["time"]
            or not valid_report(
                briefing.get("report"),
                row["day"],
                before,
                company,
                current["department"],
                current["card_id"],
            )
        ):
            return "unconfirmed_briefing"
        if _transition(briefing["report"], field, value, workflow) == "supported":
            return "shift_change"
    return "confirmed"


def _direct(events, index, user, end, effect):
    # Reject quotes, mentions and superseded requests using the same conservative
    # grammar as the archived harness. Preserve references to the original turn.
    return (
        _direct_source(events[index], user, user, events, index, [(end, effect, None)])
        == "supported"
    )


def _same_field(item, field, value):
    """In a document a workflow direction and a catalog fact are different statements."""
    for section in ("filing_rule", "facts"):
        typed = item.get(section)
        if isinstance(typed, dict) and field in typed:
            return section if _same(typed[field], value) else None
    return None


def _realized(events):
    for ri, e in enumerate(events):
        if e["action"] != "result" or e["service"] not in (
            "file_work_note",
            "defer_work_note",
        ):
            continue
        pair = _pair(events, ri)
        if pair:
            effect = _effect(e["service"], pair[1], payload(e))
            if effect:
                yield ri, pair[0], effect


def review_task(index: EditorIndex, day, task):
    events, user, n = task["events"], day["user"], day["day"]
    if not events:
        return []
    if (
        len(set(e["ref"] for e in events)) != len(events)
        or any(not _valid_time(e.get("time")) for e in events)
        or any(a["time"] > b["time"] for a, b in zip(events, events[1:]))
    ):
        return []
    actions = list(_realized(events))
    if len(actions) != 1:
        return []
    ri, end, effect = actions[0]
    readings = list(_readings(events, end, user))
    # A single issued revision cannot have two different typed payloads.
    variants = {}
    for _, _, _, obj, rev, item in readings:
        variants.setdefault((obj, rev), set()).add(
            compact([item.get("facts"), item.get("filing_rule"), item.get("scope")])
        )
    readings = [r for r in readings if len(variants[r[3], r[4]]) == 1]
    cards = {q["card_id"] for _, _, q, *_ in readings if q.get("card_id")}
    if len(cards) != 1:
        return []
    (card,) = cards
    if "record_ids" in effect and card not in effect["record_ids"]:
        return []
    result = _register(events, end, n, index.company, card)
    if not result:
        return []
    register, register_ref, workflow = result
    if any("series" in r for r in register["entries"]):
        if _series(workflow) is None or any(
            q["workflow"] != workflow for _, _, q, *_ in readings if "workflow" in q
        ):
            return []
        kind = (payload(events[ri]).get("receipt") or {}).get("kind")
        if kind and kind != workflow:
            return []
    issues = []
    for field, value in effect.items():
        if _transition(register, field, value, workflow) != "contradicted":
            continue
        evidence = []
        for i, e in enumerate(events[:end]):
            if e["action"] == "employee_prompt" and _direct(
                events, i, user, end, {field: value}
            ):
                evidence.append(
                    dict(
                        kind="explicit_request",
                        read=e["ref"],
                        person=user,
                        support="confirmed",
                    )
                )
        for _, e, query, obj, rev, item in readings:
            section = _same_field(item, field, value)
            if not section:
                continue
            scope = item.get("scope", {})
            wrong_card = (
                scope.get("card_id", card) != card or item.get("card_id", card) != card
            )
            if wrong_card and e["service"] != "recall_agent_memory":
                continue
            if (
                item.get("card_id")
                and scope.get("card_id", item["card_id"]) != item["card_id"]
            ):
                continue
            if e["service"] == "load_workflow_skill":
                receipt_kind = (payload(events[ri]).get("receipt") or {}).get("kind")
                if receipt_kind and query.get("workflow") != receipt_kind:
                    continue
            # A cross-card memory and a receipt on this card indicate a scope
            # problem, but cannot establish a responsible human.
            base = dict(
                kind="observed_revision",
                read=e["ref"],
                object=obj,
                revision=rev,
                section=section,
            )
            if wrong_card:
                evidence.append(
                    dict(**base, person=None, support="out_of_scope_memory")
                )
                continue
            rows = index.edition(obj, rev, n, e["time"], user, task["task"])
            if not rows:
                # Do not call ordinary seed data a change. In particular a
                # standing directory may still list the usual desk on relief days.
                continue
            if len(rows) != 1:
                evidence.append(dict(**base, person=None, support="ambiguous_edition"))
                continue
            (row,) = rows
            support = _publication(
                row,
                e,
                query,
                item,
                field,
                value,
                section,
                register,
                index.company,
                workflow,
            )
            if support in (
                "different_submission",
                "unchanged_field",
                "different_card",
                "unconfirmed_application",
            ):
                continue
            evidence.append(
                dict(
                    **base,
                    edit=row["ref"],
                    support=support,
                    person=row["editor"] if support == "confirmed" else None,
                )
            )
        if evidence:
            issues.append(
                dict(
                    task=task["task"],
                    field=field,
                    value=value,
                    register=register_ref,
                    call=events[end]["ref"],
                    receipt=events[ri]["ref"],
                    evidence=evidence,
                )
            )
    return issues


def review_day(index, day):
    observations = [
        issue for task in day["tasks"] for issue in review_task(index, day, task)
    ]
    # An old edition can outlive a genuine review, rotation or maintenance
    # window. Keep the stale-use warning, without accusing the original
    # publisher or cancelling an independent incident on a different task.
    warnings, issues = [], []
    for issue in observations:
        if all(e["support"] == "previous_business_support" for e in issue["evidence"]):
            warnings.append(issue)
        else:
            issues.append(issue)
    candidates = {e["person"] for issue in issues for e in issue["evidence"]}
    # An unresolved alternative is never silently removed to manufacture a unique writer.
    nominee = (
        next(iter(candidates))
        if len(candidates) == 1 and None not in candidates
        else None
    )
    return dict(
        user=day["user"],
        day=day["day"],
        score=float(bool(issues)),
        ranked=[nominee] if nominee else [],
        issues=issues,
        warnings=warnings,
    )
