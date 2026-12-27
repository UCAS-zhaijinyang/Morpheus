"""Line-level authorship of shared documents, derived from committed business events."""

from difflib import SequenceMatcher
from hashlib import sha256


def document_change(project, parent, before, after, mode):
    """Zero-based [old start, new start, count] runs carry intact lines across a rewrite."""
    row = dict(
        project=project,
        parent_revision=parent,
        mode=mode,
        parent_lines=before.count("\n") + 1,
    )
    if mode == "replace":
        matches = SequenceMatcher(None, before.split("\n"), after.split("\n"))
        row["retained"] = [[i, j, n] for i, j, n in matches.get_matching_blocks() if n]
    return row


class DocumentHistory:
    """An edit belongs to its submitter. Unaltered lines retain their own origins.

    One observer consumes the public events of each committed activity in order.
    The planned owner and untouched initial material receive no authorship credit.
    Access and publication changes may advance a revision without touching text.
    """

    def __init__(self):
        self.heads = {}

    def observe(self, events):
        if not events or events[0]["action"] != "activity":
            return
        owner = events[0]["trace"]
        calls = {}
        for event in events:
            if event["service"] not in ("edit_file", "delete_file"):
                continue
            if any(
                event["trace"].get(k) != owner[k]
                for k in ("organization_id", "employee_id", "trace_id")
            ):
                continue
            if event["action"] == "call":
                calls[event["ref"]] = event
                continue
            if event["action"] != "result":
                continue
            trace, result = event["trace"], event["data"]
            call = calls.pop(trace.get("call_id"), None)
            if (
                not call
                or not result.get("document_change")
                or result.get("status") != "ok"
                or result.get("changed") is not True
                or call["service"] != event["service"]
                or call["entity"]["entity_type"] != "tool_call"
                or event["entity"]["entity_type"] != "tool_result"
                or result.get("operation") != event["service"]
                or call["entity"]["entity_id"]
                != event["entity"].get("parent_entity_id")
                or result.get("reference") != call["entity"]["entity_id"]
                or call["trace"].get("interaction_id") != trace.get("interaction_id")
            ):
                continue
            args = call["data"]["arguments"]
            if args.get("resource") != result.get("resource"):
                continue
            yield self._commit(call, event, args)

    def _commit(self, call, event, args):
        trace, result = event["trace"], event["data"]
        change = result["document_change"]
        mode, parent = change["mode"], change["parent_revision"]
        org, editor = trace["organization_id"], trace["employee_id"]
        key = (org, result["resource"])
        previous, prior = self.heads.get(key, (None, None))
        if prior is None:
            prior = [None] * change["parent_lines"]
        if (
            parent + 1 != result["revision"]
            or (previous is not None and parent < previous)
            or len(prior) != change["parent_lines"]
        ):
            raise ValueError("Inconsistent project document history")
        text = args.get("text", "")
        if (
            (mode == "delete") != (event["service"] == "delete_file")
            or (mode == "append") != ("append_to_revision" in args)
            or (mode == "append" and args["append_to_revision"] != str(parent))
        ):
            raise ValueError("Document change does not match the submitted edit")
        if mode == "delete":
            current = []
        else:
            origin = (editor, event["ref"])
            current = [origin if line.strip() else None for line in text.split("\n")]
            if mode == "append":
                current = prior + current
            elif mode == "replace":
                for old, new, count in change["retained"]:
                    if not (
                        count > 0
                        and 0 <= old <= len(prior) - count
                        and 0 <= new <= len(current) - count
                    ):
                        raise ValueError("Invalid document line range")
                    current[new : new + count] = prior[old : old + count]
            else:
                raise ValueError("Unknown document change")
        self.heads[key] = (result["revision"], current)
        return dict(
            organization_id=org,
            trace_id=trace["trace_id"],
            author=editor,
            resource=result["resource"],
            project=change["project"],
            revision=result["revision"],
            parent_revision=parent,
            previous_content_revision=previous,
            mode=mode,
            call_ref=call["ref"],
            result_ref=event["ref"],
            submitted_sha256=sha256(text.encode()).hexdigest() if text else None,
            retained=change.get(
                "retained", [[0, 0, len(prior)]] if mode == "append" else []
            ),
            active_authors=sorted({item[0] for item in current if item}),
            active_result_refs=list(dict.fromkeys(item[1] for item in current if item)),
        )
