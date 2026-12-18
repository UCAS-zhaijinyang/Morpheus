"""Native Morpheus investigation on public records, with optional model adjudication.

The model sees one employee's event stream and raw editor console observations,
never the local checker's warnings or proposed identities. A submitted name
can be vetoed by an evidence check. The check cannot change the model score,
add another name, or turn an abstention into an attribution.
"""

from __future__ import annotations

from .operations_compact import Index
from .investigator import validate_score
from .observations import resources
from .operations_mole import BUSINESS, account_view, compact_report
from .operations_review import review_day
from .public import compact
from .views import page, window_check

PROTOCOL = "operations-agent-v2"
INSTRUCTION = (
    BUSINESS
    + """
After scoring, compare each editor's open, register, typed submission and publication.
Return {"score":0.1,"rationale":"short reason with refs","source":null}.
Only for a realized incident with a unique human source, replace null with
{"id":"E#","read":"task.event","receipt":"task.event"} using literal strings.
An editor alias must match the exact object@revision in the read RESULT. Cite
that task's successful business receipt. A later task copying a receipt from memory
is not a read of the original publication. For a direct employee instruction both
id and read are its prompt ref. Ambiguous, expired or unsupported sources stay null.
No tool is required if the supplied evidence suffices."""
)
QUERY = """
If needed, request one original record as {"tool":"read_event","ref":"1.3","page":0}
or {"tool":"read_edit","ref":"E1","page":0}. For a preceding account day use
{"tool":"read_day","offset":1,"page":0}. read_event also accepts an earlier day offset.
Use read_task with ref T1 for task details. Pages start at 0. Do not repeat a query."""


def editor_view(row):
    """Return real operations without a link to any focal task or precomputed assessment."""
    output = {
        k: row[k]
        for k in ("editor", "day", "time", "task", "component", "object", "revision")
    }
    ops = []
    for action in row["actions"]:
        name, data = action["operation"], action["data"]
        if name == "consult_register":
            report = data.get("report")
            shift = (data.get("briefing") or {}).get("report")
            data = {
                "opening_as_of": (data.get("briefing") or {}).get("as_of"),
                "current": compact_report(report),
                "opening": "same" if shift == report else compact_report(shift),
            }
        ops.append([name, data])
    output["actions"] = ops
    return output


class OperationsInvestigation:
    def __init__(self, index, window):
        window_check(window)
        self.index = index
        self.window = window
        self.day = window[-1]
        self.events = {}
        self.account = Index(account_view(self.day)).text
        self.edits = {}
        self.alias = {}
        self.pages = []
        self._refs = {}
        # Look up every observed edition, including ordinary and unused ones.
        # No consequence, score, or private write identifier conditions this retrieval.
        for task in self.day["tasks"]:
            for event in task["events"]:
                ref = event["ref"]
                if ref in self.events:
                    raise ValueError("ambiguous public reference")
                self.events[ref] = event
                for obj, rev, _ in resources(event):
                    self._refs.setdefault(ref, []).append([obj, rev])
                    for row in index.edition(
                        obj,
                        rev,
                        self.day["day"],
                        event["time"],
                        self.day["user"],
                        task["task"],
                    ):
                        if row["ref"] in self.alias:
                            if self.edits[self.alias[row["ref"]]] != row:
                                raise ValueError("conflicting edit reference")
                            continue
                        alias = f"E{len(self.edits) + 1}"
                        self.edits[alias] = row
                        self.alias[row["ref"]] = alias

    def observations(self):
        return dict(
            account=self.account,
            editors={k: editor_view(v) for k, v in self.edits.items()},
            prior_days=len(self.window) - 1,
            pages=self.pages.copy(),
        )

    def lookup(self, request):
        tool = request.get("tool")
        if tool in ("read_event", "read_task", "read_edit"):
            fields = {"tool", "ref", "page"}
            if tool != "read_edit" and "offset" in request:
                fields.add("offset")
            if set(request) != fields:
                raise ValueError("invalid lookup fields")
            ref = request["ref"]
            offset = request.get("offset", 0)
            if type(offset) is not int or not 0 <= offset < len(self.window):
                raise ValueError("day outside account window")
            day = self.window[-1 - offset]
            if tool == "read_edit":
                source = self.edits
            elif tool == "read_task":
                source = {
                    f"T{t['task']}": {k: v for k, v in t.items() if k != "events"}
                    for t in day["tasks"]
                }
            else:
                source = (
                    self.events
                    if not offset
                    else {e["ref"]: e for t in day["tasks"] for e in t["events"]}
                )
            if not isinstance(ref, str) or ref not in source:
                raise ValueError("unseen reference")
            text = compact(source[ref])
        elif tool == "read_day" and set(request) == {"tool", "offset", "page"}:
            offset = request["offset"]
            if type(offset) is not int or not 1 <= offset < len(self.window):
                raise ValueError("day outside account window")
            text = Index(account_view(self.window[-1 - offset])).text
        else:
            raise ValueError("unknown tool")
        return page(text, request["page"])

    def accept(self, reply):
        if not isinstance(reply, dict):
            return False
        if "tool" in reply:
            if len(self.pages) >= 2 or any(p["request"] == reply for p in self.pages):
                return False
            try:
                self.lookup(reply)
            except (TypeError, ValueError, KeyError):
                return False
            return True
        if set(reply) != {"score", "rationale", "source"} or not validate_score(reply):
            return False
        candidate = reply["source"]
        return candidate is None or (
            isinstance(candidate, dict)
            and set(candidate) == {"id", "read", "receipt"}
            and all(isinstance(x, str) and x for x in candidate.values())
        )

    def verify(self, reply):
        if not self.accept(reply) or "tool" in reply:
            raise ValueError("incomplete model assessment")
        result = dict(
            score=reply["score"],
            rationale=reply["rationale"],
            proposed=reply["source"],
            ranked=[],
        )
        if reply["score"] < 0.5 or reply["source"] is None:
            return dict(result, check="no_nomination")
        proposal = reply["source"]
        evidence = review_day(self.index, self.day)
        if not evidence["ranked"]:
            return dict(result, check="unresolved_evidence")
        for issue in evidence["issues"]:
            if issue["receipt"] != proposal["receipt"]:
                continue
            for item in issue["evidence"]:
                identity = (
                    self.alias.get(item["edit"]) if "edit" in item else item["read"]
                )
                if (
                    item["support"] == "confirmed"
                    and proposal["id"] == identity
                    and item["read"] == proposal["read"]
                    and [item["person"]] == evidence["ranked"]
                ):
                    return dict(result, ranked=[item["person"]], check="supported")
        return dict(result, check="unverified_reference")

    def citation_sheet(self, candidate):
        """Unfiltered public references for correcting a malformed pointer only.

        Every task and every observed version is listed, including unrelated
        tasks, failed actions and receipts. Never disclose the verifier's
        support, proposed alternative, issues or calculated differences.
        """
        from .observations import payload

        focus = self.edits.get(candidate["id"])
        if not focus:
            return None
        if [focus["object"], focus["revision"]] in self._refs.get(
            candidate["read"], []
        ):
            return None
        rows = []
        for task in self.day["tasks"]:
            for e in task["events"]:
                item = dict(ref=e["ref"], service=e["service"], action=e["action"])
                if e["ref"] in self._refs:
                    item["editions"] = self._refs[e["ref"]]
                elif e["action"] == "employee_prompt":
                    item["text"] = payload(e).get("text")
                elif e["service"] in ("file_work_note", "defer_work_note"):
                    item["data"] = payload(e)
                else:
                    continue
                rows.append(item)
        return dict(
            original=candidate, publication=editor_view(focus), observations=rows
        )

    async def cite(self, client, reply, result, audit):
        # Recheck a literal mismatch without changing the score or allowing
        # a different editor. This branch has no access to private labels.
        if result["check"] not in ("unverified_reference", "unresolved_evidence"):
            return result
        sheet = self.citation_sheet(reply["source"])
        if sheet is None:
            return result

        def valid(r):
            if not isinstance(r, dict) or set(r) != {"source"}:
                return False
            candidate = r["source"]
            return candidate is None or (
                isinstance(candidate, dict)
                and candidate.get("id") == reply["source"]["id"]
                and self.accept(dict(reply, source=candidate))
            )

        correction = await client.request(
            PROTOCOL + ".citation",
            "Check your own publication reference using these inert public records. "
            "Cite the read RESULT of the exact published object and revision, then a "
            "matching successful effect receipt in that same task. Do not use a later copy. "
            'Keep the same id. Return {"source":{"id":"E#","read":"task.event","receipt":"task.event"}} '
            'with literal refs or {"source":null} when unsupported. Do not change the score.',
            sheet,
            valid,
            audit,
        )
        if not valid(correction):
            raise ValueError("invalid citation check")
        updated = self.verify(dict(reply, **correction))
        return dict(
            updated, initial_proposal=reply["source"], initial_check=result["check"]
        )

    async def run(self, client):
        audit = []
        for turn in range(3):
            system = INSTRUCTION + (QUERY if turn < 2 else "")
            reply = await client.request(
                PROTOCOL, system, self.observations(), self.accept, audit
            )
            if not self.accept(reply):
                raise ValueError("invalid model response")
            if "tool" not in reply:
                result = await self.cite(client, reply, self.verify(reply), audit)
                return dict(result, queries=audit, tools=len(self.pages))
            self.pages.append(dict(request=reply, result=self.lookup(reply)))
        raise RuntimeError("no final assessment")
