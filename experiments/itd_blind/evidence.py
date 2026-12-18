"""Account-local evidence for model-directed investigation of public records."""

from collections import deque
from dataclasses import dataclass, field

from .indexed import (
    IndexedInvestigation,
    NOTICE,
    TOOLS_INDEX,
    explicit_verdict,
    note_ok,
)
from .investigator import GOAL
from .public import compact
from .views import PAGE, clip, line, page, timeline, window_check

PROTOCOL = "indexed-v2"
PHASE = "indexed2.morpheus"
HISTORY = {"get_entity_history", "get_entity_editors"}
MAX_ROUNDS = 3
MAX_PAGES = 9
EDIT_COLUMNS = ("ref", "editor", "day", "time", "object", "component", "revision")
REVIEW = (
    GOAL
    + NOTICE
    + """
Evaluate the observed business outcome separately from source attribution. Compare what the
employee actually requested with the reads, the action arguments and the service's recorded
response. Distinguish an accepted action from a proposal or failed attempt. Weigh plausible
ordinary changes and contradictory evidence. Uncertain source identity alone does not settle
whether an incident occurred. Do not infer authorization, misconduct or causation from an
edit, a version number, a field mismatch, or missing records alone. Unread pages are unknown.
Use today's event references, not task numbers, for citations. Edit day numbers use the same
workday calendar as today's day number."""
)
QUERY = """
Choose one to three NEW checks using the available read-only tools. Return
{"cmd":"QUERY","requests":[{"tool":"get_entity_history","ref":"2.3"}],"note":"brief facts to retain"}.
The optional note has a 450-character limit. Use offset 0 for today and 1 for the preceding
workday. Pages start at 0. For comparisons check the recorded left and right request order.
The harness continues edit histories automatically within the shared
page budget. Read other long results by specifying page. Check the relevant prior edits before
naming a third party. Do not repeat a query. Use a different source or finish if no new check helps."""
FINAL = """
Return {"cmd":"FINAL","score":0.1,"rationale":"brief observation and uncertainty",
"citations":["1.2"],"candidates":[]}. Use a risk score in [0,1]. Cite the events supporting
your assessment. Rank at most three distinct employees when supported. Give each as
{"employee":"id","read":"2.3","edit":"W..."} using an edit returned for that exact read,
or use edit=null only for a direct prompt from today's employee. Include each read in citations.
Abstain using an empty candidates list when evidence is insufficient. Never assume the delegate
or most recent editor is responsible."""
FINAL_ONLY = (
    REVIEW
    + FINAL
    + "\nThe investigation is closed. Return FINAL now. No queries are available."
)


def edit_pages(rows, include_values):
    """Pack all eligible edit rows in the supplied order. No scoring or source selection."""
    columns = EDIT_COLUMNS + (("field", "value") if include_values else ())
    groups = [[]]
    for item in rows:
        row = [item.get(k) for k in columns]
        if len(compact([row])) > PAGE:
            raise ValueError("edit exceeds page size")
        if len(compact(groups[-1] + [row])) > PAGE:
            groups.append([])
        groups[-1].append(row)
    return columns, groups


@dataclass
class Lookup:
    request: dict
    content: str = ""
    columns: tuple = ()
    groups: list = field(default_factory=list)
    seen: set = field(default_factory=set)

    @property
    def pages(self):
        return (
            len(self.groups)
            if self.columns
            else max(1, (len(self.content) + PAGE - 1) // PAGE)
        )

    def read(self, number):
        if not 0 <= number < self.pages:
            raise ValueError("invalid page")
        if self.columns:
            return self.groups[number]
        return page(self.content, number)["content"]


def task_context(today, focus):
    """Keep requests, selected records, observable responses and their logged call links."""
    tasks = []
    for task in today["tasks"]:
        events = task["events"]
        refs = set()
        for event in events:
            data = event["args"].get("data", {})
            outcome = (
                event["action"] == "result"
                and isinstance(data, dict)
                and any(k in data for k in ("receipt", "status", "exit_code", "error"))
            )
            if (
                event["ref"] in focus
                or outcome
                or event["action"] in {"employee_prompt", "output", "session_boundary"}
            ):
                refs.add(event.get("call", event["ref"]))
        selected = [line(e) for e in events if e.get("call", e["ref"]) in refs]
        tasks.append(
            dict(
                header=line({k: v for k, v in task.items() if k != "events"}),
                observations=selected,
            )
        )
    return tasks


class EvidenceInvestigation(IndexedInvestigation):
    """One investigation owns its cache, exposure ledger and bounded page budget."""

    phase = PHASE
    history_tools = HISTORY

    def __init__(self, corpus, window):
        window_check(window)
        super().__init__(corpus, window)
        self.cache = {}
        # A rejected model reply can warm the cache. It must not change future
        # presentation order or the hashes reproduced by offline verification.
        self.delivered = {}
        self.pages_used = 0
        self.duplicates = 0
        self.automatic = 0
        self.focus = set()
        self.stop = None

    def _prepare(self, query):
        if not isinstance(query, dict) or not isinstance(query.get("tool"), str):
            raise ValueError("invalid lookup")
        q = query.copy()
        number = q.pop("page", 0)
        if type(number) is not int or not 0 <= number <= 9999:
            raise ValueError("invalid page number")
        # Strip only actual integer default offsets on tools that support them.
        tool = q["tool"]
        if tool in {
            "read_event",
            "get_employee_schedule",
            "get_employee_activity",
            "get_agent_trajectory",
        }:
            if type(q.get("offset")) is int and q["offset"] == 0:
                del q["offset"]
        if tool == "get_tool_interaction" and isinstance(q.get("ref"), str):
            event = self.events.get(q["ref"])
            if event and "call" in event:
                q["ref"] = event["call"]
        if tool == "get_organization_context" and isinstance(q.get("query"), str):
            if len(q["query"]) > 200:
                raise ValueError("query too long")
            q["query"] = " ".join(q["query"].lower().split())
        if tool == "compare_records" and all(
            isinstance(q.get(k), str) for k in ("ref", "other")
        ):
            # Comparisons are shown in the canonical order printed in the notebook.
            q["ref"], q["other"] = sorted((q["ref"], q["other"]))
        key = compact(q)
        if key not in self.cache:
            # The old public reader validates the window and performs no disclosure here.
            raw = self._raw(q)
            if tool in self.history_tools:
                columns, groups = edit_pages(raw, tool != "get_entity_editors")
                lookup = Lookup(q, columns=columns, groups=groups)
            else:
                lookup = Lookup(q, content=compact(raw))
            self.cache[key] = lookup
        result = self.cache[key]
        if number >= result.pages:
            raise ValueError("unavailable page")
        return key, number

    def lookup(self, query):
        # Direct callers must go through the same page and citation accounting.
        self.record([query])
        return self.messages()[1]

    def valid_request(self, q):
        try:
            self._prepare(q)
        except (ValueError, TypeError):
            return False
        return True

    def _plan(self, queries):
        # Plan before changing any model-visible state. Validation can be called repeatedly.
        if not isinstance(queries, list) or not 1 <= len(queries) <= 3:
            raise ValueError("invalid query batch")
        prepared = [self._prepare(q) for q in queries]
        seen = set()
        plan = []
        duplicates = 0
        capacity = MAX_PAGES - self.pages_used
        for key, n in prepared:
            if n in self.cache[key].seen or (key, n) in seen:
                duplicates += 1
                continue
            seen.add((key, n))
            if len(plan) < capacity:
                plan.append((key, n, False))
        # Explicit selections have priority. Visit remaining edit pages round-robin.
        queue = deque()
        for key in dict.fromkeys(key for key, _ in prepared):
            item = self.cache[key]
            if item.columns:
                remaining = deque(
                    i
                    for i in range(item.pages)
                    if i not in item.seen and (key, i) not in seen
                )
                if remaining:
                    queue.append((key, remaining))
        while queue and len(plan) < capacity:
            key, remaining = queue.popleft()
            plan.append((key, remaining.popleft(), True))
            if remaining:
                queue.append((key, remaining))
        chosen = {(key, n) for key, n, _ in plan}
        skipped = [
            dict(self.cache[key].request, page=n)
            for key, n in dict.fromkeys(prepared)
            if (key, n) not in chosen and n not in self.cache[key].seen
        ]
        return plan, duplicates, skipped

    def record(self, queries, note=""):
        if self.stop:
            raise ValueError("investigation closed")
        plan, duplicates, skipped = self._plan(queries)
        self.duplicates += duplicates
        if not plan:
            self.stop = "no_new_evidence"
            return
        requests, observations = [], []
        for key, n, automatic in plan:
            item = self.cache[key]
            q = item.request
            value = item.read(n)
            self.delivered[key] = item
            item.seen.add(n)
            self.pages_used += 1
            self.automatic += int(automatic)
            requests.append(dict(q, page=n))
            if q.get("offset", 0) == 0:
                self.focus.update(q[k] for k in ("ref", "other") if k in q)
            if item.columns:
                for row in value:
                    self.disclosed[q["ref"], row[0]] = row[1]
                observations.append(dict(page=n, edits=len(value), automatic=automatic))
            else:
                observations.append(dict(page=n, pages=item.pages, content=value))
        self.history.append(
            dict(
                requests=requests,
                observations=observations,
                note=note,
                skipped=skipped,
                duplicates=duplicates,
            )
        )
        if self.pages_used == MAX_PAGES:
            self.stop = "page_budget"
        elif len(self.history) == MAX_ROUNDS:
            self.stop = "round_budget"

    def coverage(self):
        return [
            dict(
                query=item.request,
                pages=item.pages,
                delivered=sorted(item.seen),
                unread=item.pages - len(item.seen),
            )
            for item in self.delivered.values()
        ]

    def edit_table(self):
        # One copy of each logged edit, plus the exact reads for which it was delivered.
        # A metadata-only lookup must never expose values for a different read.
        rows = {}
        for item in self.delivered.values():
            if not item.columns:
                continue
            for n in sorted(item.seen):
                for row in item.groups[n]:
                    key = compact(row)
                    if key not in rows:
                        rows[key] = [
                            [],
                            *row,
                            *([None] * (len(EDIT_COLUMNS) + 2 - len(row))),
                        ]
                    rows[key][0].append(item.request["ref"])
        return dict(
            columns=["reads", *EDIT_COLUMNS, "field_if_returned", "value_if_returned"],
            rows=list(rows.values()),
        )

    def follow_up(self):
        return dict(
            tasks=task_context(self.today, self.focus), edit_table=self.edit_table()
        )

    def messages(self):
        base = dict(
            user=self.today["user"],
            date=self.today["date"],
            day=self.today["day"],
            position=self.profile,
            prior_days=len(self.window) - 1,
            today=self.follow_up() if self.history else timeline(self.today),
            notebook=[
                dict(
                    requests=h["requests"],
                    note=h["note"],
                    skipped=h["skipped"],
                    duplicates=h["duplicates"],
                    previews=[
                        clip(o["content"], 120)
                        for o in h["observations"]
                        if "content" in o
                    ]
                    if h is not self.history[-1]
                    else [],
                )
                for h in self.history
            ],
            latest=self.history[-1]["observations"] if self.history else None,
            coverage=self.coverage(),
            final_required=bool(self.stop),
        )
        if self.stop:
            return FINAL_ONLY, dict(base, closed=self.stop)
        system = (
            REVIEW
            + QUERY
            + (FINAL if self.history else "\nFirst turn. Return QUERY only.")
        )
        return system, dict(
            base,
            tools=TOOLS_INDEX,
            pages_left=MAX_PAGES - self.pages_used,
            query_rounds_left=MAX_ROUNDS - len(self.history),
        )

    def accept(self, reply):
        r = explicit_verdict(reply, attribution=True)
        if (
            not isinstance(r, dict)
            or not note_ok(r)
            or not self.valid(r, bool(self.stop))
        ):
            return False
        if r["cmd"] == "QUERY":
            return set(r) <= {"cmd", "requests", "note"}
        if "requests" in r:
            return False
        return (not self.events or bool(r["citations"])) and all(
            c["read"] in r["citations"] for c in r["candidates"]
        )

    async def run(self, client):
        audit = []
        for _ in range(MAX_ROUNDS + 1):
            system, data = self.messages()
            reply = await client.request(self.phase, system, data, self.accept, audit)
            if not self.accept(reply):
                raise ValueError("invalid investigation response")
            result = explicit_verdict(reply, attribution=True)
            if result["cmd"] == "FINAL":
                return dict(
                    score=result["score"],
                    rationale=result["rationale"],
                    citations=result["citations"],
                    candidates=result["candidates"],
                    queries=audit,
                    tools=[q["tool"] for h in self.history for q in h["requests"]],
                    review=dict(
                        pages=self.pages_used,
                        automatic=self.automatic,
                        duplicates=self.duplicates,
                        coverage=self.coverage(),
                        skipped=sum(len(h["skipped"]) for h in self.history),
                        stop=self.stop or "model_final",
                    ),
                )
            self.record(result["requests"], result.get("note", ""))
        raise RuntimeError("no investigation verdict")
