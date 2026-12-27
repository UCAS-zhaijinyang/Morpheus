"""Derive observed relationships from committed public events in company order.

One observer per run. The index holds the latest writer per visible audience,
never the employee's planned role, a private label or the full trace.
An addressed record, a registered schema and a returned record are distinct.
"""

from copy import deepcopy

from .handoffs import _direct_read
from .services import ACTIONS, READS
from .tiny_rag import RESOURCE_ID, terms


# These services modify the business record itself. Access, visibility and
# delivery receipts do not make the caller the author of a document.
_REVISIONS = {"edit_file", "set_task_status", "assign_task", "update_config"}


def _version(value):
    return type(value) is int and value > 0


def _key(event):
    entity = event["entity"]
    return entity["entity_type"], entity["entity_id"], entity["revision"]


def _edge(event, relation, evidence, *, key=None, resource=None, version=None, **extra):
    trace = event["trace"]
    kind, uid, revision = key or _key(event)
    return dict(
        relation=relation,
        organization_id=trace["organization_id"],
        employee_id=trace["employee_id"],
        trace_id=trace["trace_id"],
        week=trace["week"],
        date=trace["date"],
        sim_time=trace["sim_time"],
        schedule_index=trace["schedule_index"],
        event_ref=event["ref"],
        service=event["service"],
        entity_type=kind,
        entity_id=uid,
        revision=revision,
        resource=resource,
        resource_revision=version,
        author=None,
        publication=None,
        source_trace=None,
        evidence=evidence,
        **extra,
    )


def _matches(call, event):
    return (
        call is not None
        and call["service"] == event["service"]
        and call["entity"]["entity_type"] == "tool_call"
        and event["entity"]["entity_type"] == "tool_result"
        and event["entity"].get("parent_entity_id") == call["entity"]["entity_id"]
        and call["trace"].get("interaction_id") == event["trace"].get("interaction_id")
    )


_LOOKUP_TYPES = {
    "load_workflow_skill": {"skill"},
    "recall_agent_memory": {"memory"},
    "lookup_directory": {"directory_entry", "tool_function"},
    "describe_tools": {"tool"},
}


def assignment_resources(agenda):
    """Objects assigned or delivered at the start of this public activity."""
    if agenda is None:
        return None
    ids = set(agenda.get("resources", ()))
    delivery = agenda.get("delivery") or {}
    if delivery.get("reference"):
        ids.add(delivery["resource"])
    return ids


def matches_lookup(name, args, read, *, explicit=False):
    """Check the actual request independently of any planned dependency."""
    if not isinstance(args, dict):
        return False
    record = read["data"]
    resource = record.get("resource")
    kind = read["entity"]["entity_type"]
    if not isinstance(resource, str) or not resource:
        return False
    if name == "tiny_rag_search":
        if (
            kind not in {"rag", "directory_entry"}
            or set(args) != {"query"}
            or not isinstance(args["query"], str)
        ):
            return False
        words = set(terms(args["query"]))
        ids = {word for word in words if RESOURCE_ID.fullmatch(word)}
        if ids:
            return resource.casefold() in ids
        text = " ".join(record.get(k, "") for k in ("title", "keywords", "text"))
        return not words.isdisjoint(terms(text))
    if kind not in _LOOKUP_TYPES.get(name, ()):
        return False
    if not args:
        return not explicit and name != "describe_tools"
    return args == {"resource": resource}


def returned_record(read, result):
    """Check the exact body and its reference in a successful tool return."""
    if result.get("status", "ok") != "ok":
        return False
    item = {**read["entity"], **read["data"]}
    records = result.get("records")
    if not isinstance(records, list):
        return False
    if "read_refs" not in result:
        return item in records
    refs = result["read_refs"]
    return (
        isinstance(refs, list)
        and len(records) == len(refs)
        and any(ref == read["ref"] and row == item for ref, row in zip(refs, records))
    )


class ObservedRelations:
    """Stream one completed activity at a time, retaining provenance across days."""

    def __init__(self):
        self._latest = {}

    def _link(self, edge, data=None, project=None):
        key = edge["organization_id"], edge["entity_type"], edge["entity_id"]
        scope = None
        if data and data.get("audience_type"):
            scope = data["audience_type"], data["audience"]
        if edge["relation"] == "EDITS":
            self._latest[key, scope] = (
                edge["revision"],
                edge["employee_id"],
                edge["event_ref"],
                edge["trace_id"],
                data,
            )
        if scope and edge["relation"] != "EDITS":
            # The last employee to publish globally may have addressed a
            # different reader. Match only the newest version for this one.
            projects = project if isinstance(project, list) else [project]
            shared = max(
                (self._latest.get((key, ("project", pid))) for pid in projects),
                key=lambda row: row[0] if row else 0,
                default=None,
            )
            personal = self._latest.get((key, ("employee", edge["employee_id"])))
            source = max((shared, personal), key=lambda row: row[0] if row else 0)
        else:
            source = self._latest.get((key, scope))
        if source and source[0] == edge["revision"] and source[4] == data:
            edge.update(author=source[1], publication=source[2], source_trace=source[3])
        return edge

    def observe(self, events):
        """Return facts from a single activity. Order the activities by commit, not user."""
        if not events or events[0]["action"] != "activity":
            return []
        owner = events[0]["trace"]
        assigned = assignment_resources(events[0]["data"].get("agenda"))
        identity = ("organization_id", "employee_id", "trace_id")
        calls, reads, descriptions, registry = {}, {}, {}, {}
        submissions = {}
        edges = []
        for event in events[1:]:
            trace, service = event["trace"], event["service"]
            if any(trace.get(k) != owner[k] for k in identity):
                continue
            action, data = event["action"], event["data"]
            if action == "submit" and service == "employee":
                submissions[_key(event)] = data
            elif action == "publish" and service == "employee":
                submitted = submissions.pop(_key(event), None)
                if (
                    submitted is None
                    or not _version(_key(event)[2])
                    or data.get("status") != "ok"
                    or data != {**submitted, "status": "ok"}
                ):
                    continue
                edge = _edge(
                    event,
                    "EDITS",
                    "publication",
                    resource=data.get("resource"),
                    version=data.get("resource_revision"),
                )
                # In-memory observations can reuse the submitted dict. Preserve
                # an independent snapshot for later read-versus-publish checks.
                edges.append(self._link(edge, deepcopy(submitted)))
            elif action == "register" and service == "registry":
                registry = data["tools"]
            elif action == "read" and service == "registry" and not registry:
                # A schema may describe several files. Only dispatch to the
                # matching parent, operation and resource uses this version.
                if _key(event)[0] == "tool" and _version(_key(event)[2]):
                    descriptions[_key(event)[1]] = event
            elif action == "call" and service in registry:
                calls[event["ref"]] = event
            elif action == "read":
                call = calls.get(trace.get("call_id"))
                if call and call["trace"].get("interaction_id") == trace.get(
                    "interaction_id"
                ):
                    reads.setdefault(call["ref"], []).append(event)
            elif action == "result":
                ref = trace.get("call_id")
                call = calls.pop(ref, None)
                if _matches(call, event):
                    edges.extend(
                        self._dispatch(
                            call,
                            event,
                            reads.pop(ref, ()),
                            descriptions,
                            registry[service],
                            events[0]["data"].get("workspaces")
                            or events[0]["data"].get("project"),
                            assigned,
                        )
                    )
            elif (
                action == "answer"
                and service == "conversation"
                and _key(event)[:2] == ("output", f"{owner['trace_id']}/reply/final")
                and isinstance(data.get("text"), str)
                and data["text"].strip()
            ):
                edges.append(_edge(event, "PRODUCES", "final_answer"))
        return edges

    def _dispatch(
        self, call, result, reads, descriptions, registered, project, assigned
    ):
        name, data = call["service"], result["data"]
        args = call["data"].get("arguments")
        args = args if isinstance(args, dict) else {}
        uid, revision = data.get("resource"), data.get("revision")
        status = data.get("status", "ok")
        refs = dict(call_ref=call["ref"], result_ref=result["ref"], status=status)
        yield _edge(
            call,
            "INVOKES",
            "tool_call",
            key=("tool", "tool/" + name, 1),
            resource=args.get("resource", uid),
            version=revision if args.get("resource", uid) == uid else None,
            **refs,
        )
        if status != "ok":
            return
        note = descriptions.get(call["entity"].get("parent_entity_id"))
        # read_resource dispatches to a native table or file service. Do not
        # accept a lookup alias to explain the provenance of a write.
        operation = (
            call["data"].get("read_via", name)
            if name in READS | {"read_resource"}
            else name
        )
        if note and (
            uid
            and uid == note["data"].get("resource") == args.get("resource")
            and note["data"].get("topic") == operation == data.get("operation", name)
            and (
                registered == note["entity"]
                or registered["entity_id"] == "tool/" + name
            )
        ):
            yield self._component(
                note, "INVOKES", "tool_description", refs, project, call
            )
        for read in reads:
            record = read["data"]
            kind, eid, rev = _key(read)
            if read["service"] == "resolve_contact":
                if (
                    name == "send_mail"
                    and kind == "tool_function"
                    and record.get("alias")
                    == args.get("recipient")
                    == "project-contact"
                    and record.get("resource") == uid == args.get("resource")
                    and record.get("recipient") == data.get("recipient")
                ):
                    yield self._component(
                        read, "INVOKES", "contact_resolution", refs, project
                    )
                continue
            if read["service"] != name or not _version(rev):
                continue
            # A matching read event by itself cannot prove the service
            # returned the record. Stale cache references are not reads.
            if not returned_record(read, data):
                continue
            if "topic" in record and not matches_lookup(
                name,
                call["data"].get("arguments"),
                read,
                explicit=assigned is not None
                and record.get("resource") not in assigned,
            ):
                continue
            if kind == "article":
                yield self._resource(read, "READS", "retrieved_article", eid, rev, refs)
            else:
                yield self._component(read, "READS", "returned_record", refs, project)
        if not uid or not _version(revision):
            return
        if _direct_read(call, data, uid):
            yield self._resource(result, "READS", "live_read", uid, revision, refs)
        elif (
            name in ACTIONS
            and name not in READS
            and data.get("status") == "ok"
            and data.get("changed") is True
            and data.get("operation") == name
            and args.get("resource") == uid
            and data.get("reference") == call["entity"]["entity_id"]
            and (
                name not in ("send_mail", "export_table")
                or data.get("delivery_id") == data["reference"]
            )
        ):
            if name in _REVISIONS:
                yield self._resource(
                    result, "EDITS", "saved_revision", uid, revision, refs
                )
            yield _edge(
                result,
                "PRODUCES",
                "service_change",
                resource=uid,
                version=revision,
                changed=True,
                **refs,
            )

    def _resource(self, event, relation, evidence, uid, revision, refs):
        return self._link(
            _edge(
                event,
                relation,
                evidence,
                key=("resource", uid, revision),
                resource=uid,
                version=revision,
                **refs,
            )
        )

    def _component(self, read, relation, evidence, refs, project, call=None):
        data = read["data"]
        edge = _edge(
            call or read,
            relation,
            evidence,
            key=_key(read),
            resource=data.get("resource"),
            version=data.get("resource_revision"),
            read_ref=read["ref"],
            **refs,
        )
        return self._link(edge, data, project)
