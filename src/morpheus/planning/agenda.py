"""Coordinate employee objectives against a shared calendar, then bind live evidence.

Planning only reads organizational data and the ordinary service state. An agenda
never calls a service, grants access, records attendance or supplies an answer.
"""

from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
import json
from pathlib import Path
import re

from morpheus.domain.calendar import clock
from morpheus.enterprise import WORK_CONTEXT
from morpheus.enterprise.services import ACTIONS, number
from .workplace import VERSION


MENTION = re.compile(r"(?<![\w@])@([\w-]+)")
UNSUPPORTED = re.compile(
    r"\b(?:meet with|attend|join|hold|host|book|schedule|conduct|participate in|"
    r"log in|sign in|install|deploy|run code|execute code|train the model|"
    r"video call|phone call|calendar invite)\b|召开会议|参加会议|登录系统|部署上线",
    re.I,
)
TOOLS = re.compile(
    r"\b(?:"
    + "|".join(ACTIONS)
    + r"|read_resource|read_document_page|list_resources|tiny_rag_search|lookup_directory|"
    r"load_workflow_skill|recall_agent_memory|read_inbox|bash)\b",
    re.I,
)


def validate_draft(row, inputs, people, user):
    """A model proposes objectives and references, never low-level actions or receipts."""
    if not {"Activity", "Time", "Resources"} <= row.keys() or set(row) - {
        "Activity",
        "Time",
        "Resources",
        "Contact",
    }:
        raise ValueError("Expected Time, Activity, Resources and optional Contact")
    if not isinstance(row["Time"], str) or not re.fullmatch(
        r"(?:[01]\d|2[0-3]):[0-5]\d", row["Time"]
    ):
        raise ValueError("Use a single 24-hour HH:MM start time")
    text = row["Activity"]
    if (
        not isinstance(text, str)
        or not text.strip()
        or "@" in text
        or TOOLS.search(text)
        or UNSUPPORTED.search(text)
        or re.search(r"\bR\d{9}\b", text)
    ):
        raise ValueError(
            "Use a feasible business objective with contacts and IDs separate"
        )
    ids = row["Resources"]
    if (
        not isinstance(ids, list)
        or not 1 <= len(ids) <= 3
        or not all(isinstance(x, str) for x in ids)
        or len(set(ids)) != len(ids)
        or not set(ids) <= {a["id"] for a in inputs["materials"]}
    ):
        raise ValueError("Select one to three visible resources")
    peer = row.get("Contact")
    if peer is not None and (
        not isinstance(peer, str) or peer == user or peer not in people
    ):
        raise ValueError("Unknown or self contact")
    if re.match(r"(?:edit|revise|append to|rewrite)\b", text, re.I) and not any(
        a.get("may_edit_file") and a["id"] in ids for a in inputs["materials"]
    ):
        raise ValueError("A document revision needs an editable source")


@dataclass(frozen=True)
class Objective:
    text: str
    resources: tuple[str, ...]
    goal: int | None
    contact: str | None = None
    handoff: str | None = None
    side: str | None = None


def words(text):
    return set(re.findall("[a-z0-9]{4,}", text.lower())) - {
        "with",
        "from",
        "this",
        "that",
        "review",
        "status",
        "team",
        "work",
        "working",
        "notes",
        "prepare",
        "update",
        "draft",
        "report",
        "current",
        "weekly",
        "check",
    }


def focus(company, slot):
    goals = company.weekly_goals.get((slot.week, slot.user), [])
    if not goals:
        return None, ""
    tokens = words(slot.activity)
    index = max(
        range(len(goals)),
        key=lambda i: (
            len(words(goals[i]) & tokens),
            number(company.seed, slot.key, i),
        ),
    )
    return index, goals[index]


_ACTIONS = (
    r"review|draft|prepare|revise|compare|analyse|analyze|assess|summarize|"
    r"document|check|clarify|update|evaluate|identify|reconcile|compile|validate|"
    r"confirm|finalize|define|discuss|investigate|refine|outline|design|inspect|"
    r"track|audit|verify|prioritize|publish|coordinate|organize|gather|improve"
)
_SUBJECT = re.compile(rf"^(?:{_ACTIONS})\s+(?:the |a |an )?(.+)$", re.I)
_SECOND_ACTION = re.compile(
    rf"[,:]|\s+(?:with|from|to|for|by)\s+@|\s+(?:and|then|or|to)\s+(?:{_ACTIONS}|"
    r"send|email|share|schedule|meet|run|request|notify|ensure|fix|resolve|align|"
    r"edit|write|save|remove|delete|correct|submit|modify|upload|replace|forward|"
    r"create|agree|propose|adjust|log|record|address|add|apply|close|collect|follow up)\b",
    re.I,
)


def subject(activity, goal):
    """Carry a business subject across from a human calendar, not a second instruction."""
    for source in (activity, goal):
        # Parenthetical examples may contain punctuation, including e.g. and lists.
        source = re.sub(r"\([^()]*\)", " ", source)
        for phrase in re.split(r"[.;!?\n]+", source):
            phrase = re.sub(
                r"^.*?\bto (?:discuss|review)\s+", "Review ", phrase.strip(), flags=re.I
            )
            match = _SUBJECT.match(phrase)
            if not match:
                continue
            part = _SECOND_ACTION.split(match[1], maxsplit=1)[0]
            part = " ".join(part.partition("(")[0].strip(" :-").split())
            if (
                len(words(part))
                and 8 <= len(part) <= 114
                and "@" not in part
                and not re.search(
                    r"^(?:and|then|or|that|for|to|of|on|with|from|by|whether)\b|[()\[\]]",
                    part,
                    re.I,
                )
                and not re.search(
                    r"\b(?:emails?|calendar|meeting|inbox|loaf|OA|login|attendees|approved|completed|sign-off|confirmed|received|feedback|website|prior replies|tomorrow|yesterday)\b|[{}<>]",
                    part,
                    re.I,
                )
                and not TOOLS.search(part)
                and not UNSUPPORTED.search(part)
                and not re.search(
                    r"\b(?:and|for|to|the|of|on|with|from|or)$", part, re.I
                )
            ):
                return part
    return ""


# Old calendars describe human work, including activities the simulated services
# cannot perform. Keep the subject and scope the deliverable to available evidence.
OBJECTIVES = {
    "table": (
        "Analyse {source}. In your response, identify which differences merit a follow-up.",
        "Compare the entries in {source}. In your response, explain the largest variation and any limits on that comparison.",
        "Give me a short summary of {source} in your response, separating measured figures from assumptions.",
    ),
    "task": (
        "Review the owner and status of {source}. Identify the next milestone and any unresolved dependency.",
        "Check whether {source} is ready for a handover. Explain what the current task status supports.",
    ),
    "config": (
        "Review the current settings for {source}. In your response, draft a rollout recommendation and flag any missing evidence.",
        "Check the scope of {source} and tell me how to verify a proposed change.",
    ),
    "article": (
        "Review {source}. Tell me which parts of the guidance apply to the current work and which need clarification.",
        "In your response, draft a clarification for colleagues using {source}.",
    ),
    "report": (
        "Prepare an update to {source} covering the supporting evidence and outstanding questions.",
        "Revise the project summary in {source} to distinguish confirmed observations from open issues.",
        "Document the handover in {source}, including what another reviewer still needs to check.",
    ),
    "file": (
        "Review {source} for gaps that affect the current assignment. Summarize the evidence in your response.",
        "In your response, give a concise assessment of {source} and identify the next decision for its owner.",
    ),
}
TOPICS = (
    (r"permission|access review|access list|entitlement|权限", "access"),
    (r"archive|retention|retire|duplicate|归档", "retention"),
    (r"rollout|config|settings|deployment|配置", "config"),
    (r"ownership|assign|milestone|task status|backlog|任务", "task"),
    (r"analysis|analy[zs]|metric|compare|data|aggregate|reconcil|数据|统计", "table"),
    (r"guidance|policy|procedure|guideline|wiki|规范|指南", "article"),
    (r"draft|write|report|document|summar|revise|编写|更新", "report"),
)


def scoped_objective(company, slot, goal_index, goal):
    project = company.people[slot.user]["project"]
    ids = company.department_resources[project] + [
        uid
        for uid in company.projects[project]
        if company.assets[uid].kind in ("task", "config")
    ]
    seed = number(company.seed, slot.key, slot.activity)
    kind = next(
        (k for pattern, k in TOPICS if re.search(pattern, slot.activity, re.I)),
        ("article", "table", "report", "file")[seed % 4],
    )
    requested = "report" if kind in ("access", "retention") else kind
    terms = words(slot.activity + " " + goal)
    usable = [
        company.assets[uid]
        for uid in ids
        if company.access(slot.user, company.assets[uid]).view
    ]

    def weight(asset):
        return (
            len(terms & words(asset.title)),
            asset.id in company.department_resources[project],
            number(seed, asset.id),
        )

    choices = [a for a in usable if a.kind == requested]
    if kind == "report":
        choices = [
            a for a in choices if company.describe(slot.user, a)["may_edit_file"]
        ]
    if not choices:
        raise ValueError(f"No usable {requested} for {slot.key}")
    asset = max(choices, key=weight)
    material = [asset.id]
    title = f"“{asset.title}”"
    if kind == "access":
        text = f"Review access to {title} against current project membership. Explain any proposed changes in your response."
    elif kind == "retention":
        text = f"Check the retention requirements for {title}. In your response, recommend what to keep or archive and why."
    else:
        variants = OBJECTIVES[kind]
        text = variants[seed % len(variants)].format(source=title)
    if kind in ("report", "table", "file", "article"):
        other = "table" if kind in ("report", "file", "article") else "article"
        supporting = [a for a in usable if a.kind == other]
        if supporting:
            material.append(max(supporting, key=weight).id)
    # A department summary and the underlying project record are distinct.
    # Choose sources from the business objective before any experimental
    # conditions exist. Do not infer permission or a completed handoff.
    if kind in ("access", "retention", "table", "article", "file", "report"):
        kinds = (
            ("file", "report", "article")
            if kind in ("access", "retention")
            else (kind,)
        )
        records = [
            company.assets[uid]
            for uid in company.projects[project]
            if uid not in company.department_resources[project]
            and company.assets[uid].kind in kinds
            and company.access(slot.user, company.assets[uid]).view
        ]
        if records:
            source = max(
                records, key=lambda a: (len(terms & words(a.title)), number(seed, a.id))
            )
            if kind in ("access", "retention") or terms & words(source.title):
                material.append(source.id)
                text += f" Check whether “{source.title}” supports this assessment."
    topic = subject(slot.activity, goal)
    if topic:
        text += f" Focus on {topic}."
    return Objective(text, tuple(material), goal_index)


class Agenda:
    """A fixed plan plus changes observable when the corresponding activity starts."""

    def __init__(self, company, slots, proposals):
        self.company = company
        self.active = {s.user for s in slots}
        self.items = {}
        self.first = {}
        self.receipts = {}
        self.last_work = defaultdict(dict)
        self.live = {}
        self.counts = Counter()
        by_day = defaultdict(list)
        requested = {}
        for s in slots:
            by_day[s.ordinal, s.user].append(s)
            self.first.setdefault(s.key[:3], s.key)
            i, goal = focus(company, s)
            if s.key in proposals:
                ids, peer = proposals[s.key]
                if any(
                    not company.access(s.user, company.assets[uid]).view for uid in ids
                ):
                    raise ValueError(f"Unauthorized material for {s.key}")
                obj = Objective(s.activity, ids, i)
                names = [peer] if peer else []
                self.counts["model_objectives"] += 1
            else:
                obj = scoped_objective(company, s, i, goal)
                names = list(dict.fromkeys(MENTION.findall(s.activity)))
                self.counts["adapted_objectives"] += 1
            if names:
                requested[s.key] = [u for u in names if u != s.user]
            self.items[s.key] = obj
        self._coordinate(slots, requested, by_day)

    def _coordinate(self, slots, requested, by_day):
        # One outgoing and one incoming commitment at most per employee-day.
        # Prefer a reciprocal request; never substitute a different named colleague.
        outgoing, incoming = set(), set()
        for s in slots:
            peers = requested.get(s.key)
            if not peers or s.key[:3] in outgoing or self.items[s.key].handoff:
                continue
            candidates = []
            for peer in peers:
                for d in (s.ordinal, s.ordinal + 1):
                    if (peer, d) in incoming:
                        continue
                    for target in by_day.get((d, peer), ()):
                        if self.items[target.key].handoff:
                            continue
                        if d == s.ordinal and clock(target.time) - clock(s.time) < 40:
                            continue
                        reciprocal = s.user in requested.get(target.key, ())
                        candidates.append(
                            (not reciprocal, d, target.time, peer, target.index, target)
                        )
            if not candidates:
                continue
            target = min(candidates)[-1]
            outgoing.add(s.key[:3])
            incoming.add((target.user, target.ordinal))
            self.link(s, target)
        for key, peers in requested.items():
            obj = self.items[key]
            if obj.handoff:
                continue
            available = any(peer in self.active for peer in peers)
            self.counts["no_free_slot" if available else "contact_not_active"] += 1
            self.items[key] = replace(
                obj,
                text=obj.text
                + " List the outstanding questions in your response for a later review.",
            )

    def link(self, sender, recipient):
        c = self.company
        left, right = self.items[sender.key], self.items[recipient.key]
        common = c.people[sender.user]["project"] == c.people[recipient.user]["project"]
        # For another project, reference only an internal collaboration document.
        # Knowing a colleague never makes that document readable to the colleague.
        uid = left.resources[0]
        if not common or c.assets[uid].kind not in ("file", "report", "article"):
            project = c.people[sender.user]["project"]
            uid = next(
                key
                for key in c.department_resources[project]
                if c.assets[key].classification == "internal"
                and c.assets[key].kind == "report"
            )
        title = c.assets[uid].title
        handoff = f"H{number(c.industry, sender.key, recipient.key):012x}"
        # Preserve the employee's own business objective on each side.
        source_ids = tuple(dict.fromkeys((uid, *left.resources)))
        transfer = (
            f"Send @{recipient.user} your findings in the body of an email and attach the current copy of “{title}” for reference."
            if re.search(r"\be-?mail\b", sender.activity, re.I)
            else f"Share the current copy of “{title}” with @{recipient.user} for review."
        )
        self.items[sender.key] = replace(
            left,
            resources=source_ids,
            contact=recipient.user,
            handoff=handoff,
            side="send",
            text=left.text + " " + transfer,
        )
        self.items[recipient.key] = replace(
            right,
            contact=sender.user,
            handoff=handoff,
            side="review",
            text=right.text + f" Check for a copy of “{title}” from @{sender.user}. "
            "If available, identify its implications for your work. Otherwise note the open dependency.",
        )
        self.counts["handoffs"] += 1
        self.counts["cross_day_handoffs"] += sender.ordinal != recipient.ordinal
        self.counts["cross_department_handoffs"] += (
            c.people[sender.user]["department"]
            != c.people[recipient.user]["department"]
        )

    def compile(self, slots):
        return [replace(s, activity=self.items[s.key].text) for s in slots]

    def rows(self, slots):
        for s in slots:
            person = self.company.people[s.user]
            obj = self.items[s.key]
            goals = self.company.weekly_goals.get((s.week, s.user), ())
            yield dict(
                user=s.user,
                week=s.week,
                day=s.day,
                time=s.time,
                index=s.index,
                department=person["department"],
                department_head=self.company.department_heads.get(s.user),
                planning_protocol=self.company.planning_protocols.get(s.key[:3]),
                weekly_goal=goals[obj.goal] if obj.goal is not None else None,
                project=person["project"],
                **asdict(obj),
            )

    def lines(self, slots):
        for row in self.rows(slots):
            yield (
                json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n"
            ).encode()

    def digest(self, slots):
        h = sha256()
        for line in self.lines(slots):
            h.update(line)
        return h.hexdigest()

    def verify(self, directory: Path, slots):
        meta = json.loads((directory / "manifest.json").read_text())
        if (
            meta.get("work_context") != WORK_CONTEXT
            or meta.get("schedule_version") != VERSION
            or meta.get("status") != "planned"
            or meta.get("industry") != self.company.industry
            or meta.get("seed") != self.company.seed
            or meta.get("resource_digest") != self.company.resource_digest
            or sha256((directory / "resources.json").read_bytes()).hexdigest()
            != meta["resource_digest"]
            or meta.get("calendar_digest") != self.digest(slots)
            or sha256((directory / "agenda.jsonl").read_bytes()).hexdigest()
            != meta["calendar_digest"]
        ):
            raise ValueError(
                "Reviewed agenda, work context, cohort, goals or project resources have changed"
            )

    def context(self, slot):
        if slot.key in self.live:
            return self.live[slot.key]
        obj = self.items[slot.key]
        c = self.company
        meta = {"resources": []}
        for original in obj.resources:
            uid = original
            while uid in c.successors:
                uid = c.successors[uid]
            if not c.access(slot.user, c.assets[uid]).view:
                continue
            meta["resources"].append(uid)
            if uid != original:
                meta.setdefault("working_copies", []).append(
                    dict(original=original, current=uid)
                )
        if obj.goal is not None:
            meta["weekly_goal_index"] = obj.goal
        if obj.handoff:
            meta.update(handoff=obj.handoff, contact=obj.contact, side=obj.side)
        return meta

    def resources_for(self, slot):
        """Business records in scope, independent of any experimental label."""
        ctx = self.context(slot)
        ids = list(ctx["resources"])
        delivery = ctx.get("delivery")
        if delivery and delivery.get("reference"):
            ids.append(delivery["resource"])
        c = self.company
        return tuple(
            uid
            for uid in dict.fromkeys(ids)
            if (asset := c.assets.get(uid)) is not None
            and asset.project == c.people[slot.user]["project"]
            and c.access(slot.user, asset).view
        )

    def start(self, slot):
        """Resolve against current service state only, with no assumptions about success."""
        c = self.company
        obj = self.items[slot.key]
        ctx = self.context(slot)
        text = obj.text
        if len(ctx["resources"]) != len(obj.resources):
            text = (
                "One or more planned sources are unavailable. "
                "Reassess the assignment using the material still available. "
                "Identify any missing source and what can be established without it."
            )
            if obj.contact:
                text += f" Note the impact on the planned exchange with @{obj.contact}."
        if ctx.get("working_copies"):
            text += (
                " The original material is no longer available. Check the replacement "
                "working copy before using it. Prior contents and permissions were not restored."
            )
        elif (
            obj.side == "send"
            and ctx["resources"]
            and len(ctx["resources"]) == len(obj.resources)
            and "Share the current copy of “" in obj.text
        ):
            # Existing ownership or an explicit reader entry makes another
            # share a no-op. Clarify the delivery for just the named colleague.
            asset = c.assets[ctx["resources"][0]]
            if obj.contact == asset.owner or obj.contact in asset.readers:
                text += (
                    f" For this review, deliver the current copy only to @{obj.contact}."
                    f" If @{obj.contact} can already open it, please get the copy to "
                    f"@{obj.contact} in a single message with the file attached."
                )
        if obj.side == "review":
            receipt = self.receipts.get(obj.handoff)
            if receipt:
                ctx["delivery"] = receipt
                text += f" A delivery from @{obj.contact} is recorded. Check its contents before relying on it."
            else:
                text += " No matching delivery is recorded yet."
        if slot.key == self.first[slot.key[:3]]:
            previous = self.last_work.pop(slot.user, {})
            for uid, (day, old_revision) in reversed(previous.items()):
                asset = c.assets[uid]
                if day != slot.ordinal - 1 or not c.access(slot.user, asset).view:
                    continue
                if (
                    asset.kind == "task"
                    and asset.owner == slot.user
                    and asset.stage != "complete"
                ):
                    text += f" Revisit your open task “{asset.title}” and identify the next step."
                elif (
                    asset.kind in ("file", "report", "article")
                    and asset.revision != old_revision
                ):
                    text += f" Check the newer version of “{asset.title}” for changes affecting this work."
                else:
                    continue
                ctx["previous_revision"] = dict(resource=uid, revision=old_revision)
                if uid not in ctx["resources"]:
                    ctx["resources"].append(uid)
                break
        self.live[slot.key] = ctx
        return replace(slot, activity=text)

    def observe(self, slot, events):
        """Only real public service results can satisfy a scheduled delivery."""
        obj = self.items[slot.key]
        ctx = self.live[slot.key]
        replacements = {
            v["original"]: v["current"] for v in ctx.get("working_copies", ())
        }
        expected = replacements.get(obj.resources[0], obj.resources[0])
        for event in events:
            result = event["data"]
            if event["action"] != "result" or result.get("status", "ok") != "ok":
                continue
            uid = result.get("resource")
            if uid not in self.company.assets:
                continue
            asset = self.company.assets[uid]
            if (
                obj.side == "send"
                and uid == expected
                and uid in ctx["resources"]
                and result.get("changed")
                and result.get("recipient") == obj.contact
                and result.get("operation") in ("send_mail", "share_file")
                and result.get("reference")
                # A read grant does not supersede the delivered snapshot or
                # its message. Keep the latest matching email in either order.
                and (
                    result["operation"] == "send_mail"
                    or self.receipts.get(obj.handoff, {}).get("via") != "send_mail"
                )
            ):
                self.receipts[obj.handoff] = dict(
                    reference=result["reference"],
                    resource=uid,
                    revision=result["revision"],
                    via=result["operation"],
                )
            if uid in ctx["resources"] and result.get("revision"):
                if asset.kind in ("file", "report", "article", "task"):
                    self.last_work[slot.user][uid] = slot.ordinal, result["revision"]
