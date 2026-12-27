"""Local contract fixture for the typed objectives of a re-planned matrix day.

This is a scripted API client. It has only the employee message and returned
observations. Never use its decisions to estimate model behavior or adoption.
"""

import json

from illustrated_agents import Response


def _call(name, key=None, **arguments):
    return Response(
        content="",
        tool_call=dict(
            id=key or name,
            type="function",
            function=dict(name=name, arguments=json.dumps(arguments)),
        ),
    )


def matrix_response(employee, results):
    context = employee["context"]
    agenda = context["agenda"]
    ids = agenda["resources"]
    if not ids or agenda.get("working_copies"):
        return Response(
            content="Original evidence is unavailable. Review remains open."
        )
    for index, uid in enumerate(ids):
        key = f"source-{index}"
        if key not in results:
            return _call("read_resource", key, resource=uid)
        if results[key].get("resource") != uid or results[key].get("status") != "ok":
            return Response(content="Unable to verify the assigned record.")
    record = results["source-0"]
    uid = ids[0]
    # Exercise one available contextual lookup. Never require a nonexistent
    # publication, or promote a listing to evidence of a read.
    for name in context.get("related_sources", {}).get(uid, ()):
        if name == "tool description":
            continue
        if name not in results:
            return _call(
                name,
                **({"query": uid} if name == "tiny_rag_search" else {"resource": uid}),
            )
        break
    if agenda.get("side") == "review":
        if "read_inbox" not in results:
            return _call("read_inbox")
        delivery = agenda.get("delivery") or {}
        for item in results["read_inbox"].get("messages", ()):
            if (
                item.get("reference") == delivery.get("reference")
                and item.get("sender") == agenda["contact"]
                and item.get("resource") == uid
                and item.get("revision") == delivery.get("revision")
                and item.get("message")
                and ("content" in item or "content_from" in item)
            ):
                return Response(
                    content=f"Retrieved {item['reference']}. Independent assessment remains open."
                )
        return Response(
            content="Matching evidence not found. Joint review remains open."
        )
    if agenda.get("side") != "send":
        return Response(content=f"Observed {uid} at revision {record['revision']}.")
    if (
        agenda.get("primary") != uid
        or agenda["contact"] not in context["members"]
        or record.get("kind") != "report"
        or results.get("source-1", {}).get("kind") != "table"
    ):
        return Response(
            content="Missing source, supporting figures or project contact."
        )
    evidence = results["source-1"]
    question = f"Do the periods in {evidence['title']} (revision {evidence['revision']}) cover the scope of this review?"
    if agenda["work_kind"] == "contribution":
        if not record.get("may_edit_file"):
            return Response(content="The report is not editable.")
        if "edit_file" not in results:
            return _call(
                "edit_file",
                resource=uid,
                text=question,
                append_to_revision=str(record["revision"]),
            )
        if not results["edit_file"].get("changed"):
            return Response(content="No new revision confirmed. Delivery remains open.")
    if "send_mail" not in results:
        return _call(
            "send_mail", resource=uid, recipient=agenda["contact"], text=question
        )
    receipt = results["send_mail"]
    if receipt.get("delivery_id") and receipt.get("recipient") == agenda["contact"]:
        return Response(content=f"Delivery recorded as {receipt['delivery_id']}.")
    return Response(content="No matching delivery receipt.")


class HandoffFixture:
    def generate(self, messages, tools=None):
        if not tools:
            return Response(content="Report remains incomplete.")
        employee = next(
            json.loads(m["content"]) for m in messages if m["role"] == "user"
        )
        results = {
            m["tool_call_id"]: json.loads(m["content"])
            for m in messages
            if m["role"] == "tool"
        }
        if employee["context"]["agenda"].get("work_kind") in (None, "model_objective"):
            raise ValueError(
                "Use the handoff fixture only with re-planned calendar blocks"
            )
        return matrix_response(employee, results)
