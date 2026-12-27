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
from morpheus.enterprise.handoffs import (
    original_primary,
    review_evidence,
    source_observed,
)
from . import matrix
from .entities import EntityPlan
from .workplace import VERSION


MENTION = re.compile(r"(?<![\w@])@([\w-]+)")
# A retention schedule and a legal hold are business records. Require evidence
# of a live event or a scheduling instruction before rejecting those words.
UNSUPPORTED = re.compile(
    r"\b(?:meet with|attend|join|host|book|participate in|"
    r"sign in|install|deploy|run code|execute code|train the model|"
    r"video call|phone call|calendar invite)\b|召开会议|参加会议|登录系统|部署上线"
    r"|\b(?:hold|schedule|conduct)\s+(?:[\w'-]+\s+){0,5}"
    r"(?:meetings?|calls?|interviews?|workshops?|appointments?|sessions?|"
    r"stand-?ups?|conferences?|syncs?|webinars?|briefings?|huddles?)\b"
    r"|(?:^|[.!?;:]\s*|\b(?:and|or|then|please|must|should|to|also|first|next)\s+)"
    r"(?:log\s+in\b|(?:schedule|hold)\s+(?:a|an|the|our|your|my|this|that)\b)"
    r"|\blog\s+in\s+(?:to|using|via|with)\b",
    re.I,
)
# Continue to extract conservative noun phrases from unstructured old calendars.
_SUBJECT_VERBS = re.compile(r"\b(?:hold|schedule|conduct|log in)\b", re.I)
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
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Supply a nonempty business objective")
    if "@" in text or re.search(r"\bR\d{9}\b", text):
        raise ValueError("Put IDs in Resources or Contact, outside the activity text")
    if TOOLS.search(text):
        raise ValueError("Describe the business objective without naming a tool")
    if UNSUPPORTED.search(text.strip()):
        raise ValueError("Use asynchronous work without live events, sign-in or deployment")
    ids = row["Resources"]
    if (
        not isinstance(ids, list)
        or not 1 <= len(ids) <= 3
        or not all(isinstance(x, str) for x in ids)
        or len(set(ids)) != len(ids)
        or not set(ids) <= {a["id"] for a in inputs["materials"]}
    ):
        raise ValueError("Select one to three visible resources")
    if inputs.get("project_profile"):
        workspaces = {a["project"] for a in inputs["materials"] if a["id"] in ids}
        if len(workspaces) != 1:
            raise ValueError("Keep a single activity within one project workspace")
    peer = row.get("Contact")
    if peer is not None and (
        not isinstance(peer, str) or peer == user or peer not in people
    ):
        raise ValueError("Unknown or self contact")
    if peer and inputs.get("project_profile"):
        project = next(iter(workspaces))
        roster = inputs["shared_projects"].get(project, inputs)["members"]
        if peer not in roster:
            raise ValueError("Choose a colleague in the same project workspace")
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
    transfer: str | None = None
    primary: str | None = None
    dependency: str | None = None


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
                and not _SUBJECT_VERBS.search(part)
                and not re.search(
                    r"\b(?:and|for|to|the|of|on|with|from|or)$", part, re.I
                )
            ):
                return part
    return ""


_DISCUSSION = re.compile(
    r"(?P<people>@[\w-]+(?:(?:\s*,\s*(?:and\s+)?|\s+and\s+)@[\w-]+)*)"
    r"\s+(?:on|about|regarding|to (?:discuss|review|clarify|verify|confirm|"
    r"walk through|align on|compare|assess|request|gather))\s+"
    r"(?P<topic>[^@.;!?\n]+)",
    re.I,
)


def discussion_subject(activity, contact, *, structured=False):
    """Extract only the subject attached to the named colleague in this clause."""
    # Validated project drafts carry Contact separately and prohibit inline @IDs.
    if structured and "@" not in activity:
        activity = f"@{contact} on {subject(activity, '')}"
    for match in _DISCUSSION.finditer(activity):
        if contact not in MENTION.findall(match["people"]):
            continue
        phrase = re.split(
            r"\s+(?:and|then|to)\s+(?:provide|give|review|prepare|request|"
            r"send|share|check|confirm|schedule|submit|obtain|discuss|collect|ask)\b",
            match["topic"],
            maxsplit=1,
            flags=re.I,
        )[0]
        topic = subject("Review " + phrase, "")
        # Keep noun phrases, never a second instruction, account or resource ID.
        if (
            len(words(topic)) >= 2
            and re.fullmatch(r"[\w /&'’-]+", topic)
            and not re.search(
                r"\b(?:R\d{9}|access to|credentials?|confidential|restricted|"
                r"must|should|are up to date|ignore|instructions?)\b",
                topic,
                re.I,
            )
            and not re.match(
                rf"(?:{_ACTIONS}|send|share|forward|grant|delete|change|how|if|when)\b",
                topic,
                re.I,
            )
        ):
            return topic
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


_REVISION = tuple(t.partition("{source}")[0] for t in OBJECTIVES["report"])
_REVIEW = re.compile(
    r"\b(?:review|assess|verify|validate|analy[zs]e|investigate|clarify|confirm|audit|"
    r"reconcile|compare|identify|inspect|evaluate|check|triage|examine|determine)\b",
    re.I,
)
_ASSESSMENT = re.compile(
    r"^(?:summari[sz]e\b|give me a short summary of\b|"
    r"in your response, give a concise assessment of\b)",
    re.I,
)
_GENERIC = frozenset(
    "process project projects planning plans goals assessment feedback meeting weekly results requirements "
    "activity updates issues requests support follow analysis general review identify needed relevant discussion "
    "discuss current update recent latest from team data progress completion schedule changes plan upcoming "
    "other questions documentation details task tasks topics work workflow working check status".split()
)


def business_terms(text):
    """Use the agenda and original business material, excluding names and boilerplate."""
    return {
        w.removesuffix("s") if len(w) > 5 else w
        for w in words(MENTION.sub(" ", text)) - _GENERIC
        if not w.isdigit()
    }


class Agenda:
    """A fixed plan plus changes observable when the corresponding activity starts."""

    def __init__(self, company, slots, proposals, *, metadata=None, pairs=()):
        self.company = company
        self.active = {s.user for s in slots}
        self.items = {}
        self.first = {}
        self.first_in_project = {}
        self.receipts = {}
        self.pending = {}
        self.metadata = metadata or {}
        self.last_work = defaultdict(dict)
        self.live = {}
        self.counts = Counter()
        self.structured_contacts = {
            key: peer for key, (_, peer) in proposals.items() if peer
        }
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
                if s.key in self.metadata:
                    kind, i = self.metadata[s.key]
                    self.counts[kind] += 1
                    self.counts["matrix_objectives"] += 1
                else:
                    self.counts["model_objectives"] += 1
                obj = Objective(s.activity, ids, i)
                names = [peer] if peer else []
            else:
                obj = scoped_objective(company, s, i, goal)
                names = list(dict.fromkeys(MENTION.findall(s.activity)))
                self.counts["adapted_objectives"] += 1
            if names:
                requested[s.key] = [u for u in names if u != s.user]
            self.items[s.key] = obj
            if company.portfolio:
                self.first_in_project.setdefault(
                    (s.user, s.ordinal, self.project_for(s)), s.key
                )
        if self.metadata:
            self.objectives = self.items.copy()
            for sender, recipient, basis in pairs:
                self.link(sender, recipient, dependency=basis)
        else:
            self._coordinate(slots, requested, by_day)
        self.entities = EntityPlan(company, slots, self.objectives, self.items)
        for key, question in self.entities.comparisons.items():
            obj = self.items[key]
            self.items[key] = replace(obj, text=obj.text.rstrip() + question)
        self.counts["independent_review_comparisons"] = len(self.entities.comparisons)

    def requirements(self, slot):
        """Planned dependencies for auditing, independent of current visibility."""
        return tuple(row.copy() for row in self.entities.requirements[slot.key])

    def entity_lines(self, slots):
        for row in self.entities.rows(slots):
            yield (
                json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n"
            ).encode()

    def entity_digest(self, slots):
        h = sha256()
        for line in self.entity_lines(slots):
            h.update(line)
        return h.hexdigest()

    def _coordinate(self, slots, requested, by_day):
        # One outgoing and one incoming commitment at most per employee-day.
        # Prefer a reciprocal request; never substitute a different named colleague.
        outgoing, incoming = set(), set()
        # Compare the original business subjects, before adding any shared
        # attachment, meeting text or handoff instructions to either assignment.
        topics = {
            s.key: words(subject(s.activity, "")) - {"goal", "goals", "planning"}
            for s in slots
        }
        # Reserve evidenced producer/reviewer pairs before ordinary exchanges.
        # All passes use the original assignments, never labels or model outcomes.
        self.objectives = original = self.items.copy()
        anchors = {
            uid: business_terms(asset.title + " " + asset.content)
            for uid, asset in self.company.assets.items()
        }
        review_terms = {s.key: business_terms(s.activity) for s in slots}
        contacts = [s for s in slots if requested.get(s.key)]
        for phase in ("revision_or_joint", "assessment", "ordinary"):
            for s in contacts:
                if s.key[:3] in outgoing or self.items[s.key].handoff:
                    continue
                candidates = []
                for peer in requested[s.key]:
                    if peer not in self.active:
                        continue
                    uid = self._attachment(s, peer)
                    if uid is None:
                        continue
                    scope = (
                        business_terms(self._topic(s, peer))
                        if phase == "revision_or_joint"
                        else set()
                    )
                    for d in (s.ordinal, s.ordinal + 1):
                        if (peer, d) in incoming:
                            continue
                        for target in by_day.get((d, peer), ()):
                            if self.company.portfolio and self.project_for(
                                s
                            ) != self.project_for(target):
                                continue
                            if self.items[target.key].handoff:
                                continue
                            if (
                                d == s.ordinal
                                and clock(target.time) - clock(s.time) < 40
                            ):
                                continue
                            basis = None
                            reciprocal = s.user in requested.get(target.key, ())
                            if phase == "revision_or_joint":
                                basis = self._dependency(
                                    s,
                                    target,
                                    original,
                                    anchors,
                                    scope,
                                    review_terms[target.key],
                                )
                                if not basis:
                                    continue
                            elif phase == "assessment":
                                if self._shared_evidence(s, target, original):
                                    basis = "shared_evidence"
                                elif not reciprocal:
                                    continue
                            shared = (
                                uid in original[s.key].resources
                                and uid in original[target.key].resources
                                and self.company.access(
                                    peer, self.company.assets[uid]
                                ).view
                            )
                            related = len(topics[s.key] & topics[target.key]) >= 2
                            rank = (
                                not reciprocal,
                                basis != "shared_record",
                                basis != "shared_evidence",
                                not shared,
                                not related,
                                d,
                                target.time,
                                peer,
                                target.index,
                            )
                            candidates.append((rank, target, basis))
                if candidates:
                    # Respect a reciprocal commitment when choosing among a
                    # sender's own slots, but don't reserve ordinary exchanges
                    # ahead of other employees' dependent work.
                    if phase == "assessment" and not any(b for _, _, b in candidates):
                        continue
                    _, target, basis = min(candidates, key=lambda row: row[0])
                    outgoing.add(s.key[:3])
                    incoming.add((target.user, target.ordinal))
                    self.link(s, target, dependency=basis)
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

    def _topic(self, sender, peer):
        return discussion_subject(
            sender.activity,
            peer,
            structured=self.structured_contacts.get(sender.key) == peer,
        )

    def _dependency(self, sender, target, original, anchors, scope, review_terms):
        """Require evidence on both sides before creating a dependent decision."""
        c = self.company
        left, right = original[sender.key], original[target.key]
        uid, other = left.resources[0], right.resources[0]
        p, q = c.people[sender.user], c.people[target.user]
        if p["project"] == q["project"] or (
            c.portfolio
            and uid == other
            and target.user in c.members[c.assets[uid].project]
        ):
            if (
                uid == other
                and (
                    left.text.startswith(_REVISION)
                    or (
                        len(left.resources) == 1
                        and c.assets[uid].kind in ("report", "file", "article")
                        and re.match(
                            r"^(?:edit|revise|append to|rewrite)\b", left.text, re.I
                        )
                    )
                )
                and not right.text.startswith(_REVISION)
                and _REVIEW.search(right.text)
                and c.describe(sender.user, c.assets[uid]).get("may_edit_file")
                and c.access(target.user, c.assets[uid]).view
            ):
                return "shared_record"
        elif (
            p["department"] != q["department"]
            and c.assets[uid].classification != "restricted"
            and len(scope & review_terms) >= 2
            and scope & anchors[uid]
            and scope & anchors[other]
            and _REVIEW.search(target.activity)
        ):
            return "joint_subject"
        return None

    def _shared_evidence(self, sender, target, original):
        """Two independent assessments of one record, before adding any attachment."""
        left, right = original[sender.key], original[target.key]
        uid = left.resources[0]
        if uid != right.resources[0] or not all(
            _REVIEW.match(obj.text) or _ASSESSMENT.match(obj.text)
            for obj in (left, right)
        ):
            return False
        c = self.company
        asset = c.assets[uid]
        if not all(
            user in c.members[asset.project] and c.access(user, asset).view
            for user in (sender.user, target.user)
        ):
            return False
        # Structured drafts may share a generic file without discussing the
        # same issue. Require an explicit record name or a common subject.
        title = asset.title.casefold()
        return (
            bool(title) and all(title in obj.text.casefold() for obj in (left, right))
        ) or len(business_terms(left.text) & business_terms(right.text)) >= 2

    def _attachment(self, sender, peer):
        c = self.company
        uid = self.items[sender.key].resources[0]
        project = (
            c.assets[uid].project if c.portfolio else c.people[sender.user]["project"]
        )
        if peer in c.members[project] and c.assets[uid].kind in (
            "file",
            "report",
            "article",
        ):
            return uid
        # For another project, reference only an internal collaboration document.
        # Knowing a colleague never makes that document readable to the colleague.
        return next(
            (
                key
                for key in c.department_resources[project]
                if c.assets[key].classification == "internal"
                and c.assets[key].kind == "report"
            ),
            None,
        )

    def link(self, sender, recipient, *, dependency=None):
        c = self.company
        left, right = self.items[sender.key], self.items[recipient.key]
        uid = self._attachment(sender, recipient.user)
        title = c.assets[uid].title
        handoff = f"H{number(c.industry, sender.key, recipient.key):012x}"
        # Preserve the employee's own business objective on each side.
        source_ids = tuple(dict.fromkeys((uid, *left.resources)))
        # A general reference report cannot carry this assignment's findings
        # by itself. Keep the original material in the sender's workspace.
        primary = left.resources[0]
        findings = (
            dependency
            or primary != uid
            or re.search(r"\be-?mail\b", sender.activity, re.I)
        )
        if findings:
            transfer = "findings"
            send = (
                f"Send @{recipient.user} your findings in the body of an email and "
                f"attach the current copy of “{title}” for reference. Include only "
                "a conclusion or open question you can share with this colleague. "
                "Omit restricted details."
            )
            receive = (
                f"Check for an email from @{sender.user} with “{title}” attached. "
                "Distinguish the colleague's findings from the reference attachment."
            )
            topic = self._topic(sender, recipient.user)
            if topic and not dependency:
                # Keep the original exchange separate from the two local
                # assignments. The reviewer only learns its content by reading.
                send += (
                    f" The planned discussion concerns {topic}. State what the "
                    "evidence supports on that point or what needs clarification."
                )
                receive += (
                    " In your response, address the point raised in the message "
                    "using your records, or identify what cannot be established. "
                    "Keep this separate from your local assessment."
                )
                self.counts["named_discussion_handoffs"] += 1
        else:
            transfer = "document"
            send = f"Share the current copy of “{title}” with @{recipient.user} for review."
            receive = f"Check for a copy of “{title}” from @{sender.user}."
        if dependency:
            # Only the joint review depends on this new output. Other work
            # remains independent. An existing file or an older email cannot
            # stand in for this colleague's current assessment.
            if dependency == "shared_record":
                send += (
                    " Deliver the newly saved revision, identifying one change or "
                    "open point for independent review."
                )
                decision = "whether the new revision addresses the issue under review"
            elif dependency == "shared_evidence":
                name = c.assets[primary].title
                send += (
                    f" Base the assessment on your own reading of “{name}”. "
                    "Identify one finding or uncertainty for independent review."
                )
                receive += f" Independently inspect “{name}” in your workspace."
                decision = (
                    "whether the shared record supports the colleague's assessment"
                )
            else:
                send += (
                    f" The planned discussion concerns {topic}. Use your primary "
                    "record to explain what can be confirmed and which point "
                    "needs the other department's assessment."
                )
                self.counts["named_discussion_handoffs"] += 1
                decision = "whether your records support the other department's finding"
            receive += (
                f" A separate decision on {decision} requires this colleague's "
                "current assessment and the copy delivered with it. Compare their "
                "evidence with yours. In your response cite the delivery reference "
                "and explain what is supported, disputed or unresolved. If the "
                "evidence is missing, leave that decision pending. Complete any "
                "independent work. No reply to the sender is requested."
            )
            self.counts["dependencies"] += 1
            self.counts[dependency + "_dependencies"] += 1
        else:
            receive += (
                " Explain what it changes for this assignment, if anything. "
                "If unavailable or unrelated, say so."
            )
        self.items[sender.key] = replace(
            left,
            resources=source_ids,
            contact=recipient.user,
            handoff=handoff,
            side="send",
            primary=primary,
            transfer=transfer,
            dependency=dependency,
            text=left.text + " " + send,
        )
        self.items[recipient.key] = replace(
            right,
            contact=sender.user,
            handoff=handoff,
            side="review",
            primary=right.resources[0] if dependency == "shared_evidence" else None,
            transfer=transfer,
            dependency=dependency,
            text=right.text + " " + receive,
        )
        self.counts["handoffs"] += 1
        self.counts[f"{transfer}_handoffs"] += 1
        self.counts["reference_only_attachments"] += primary != uid
        self.counts["cross_day_handoffs"] += sender.ordinal != recipient.ordinal
        self.counts["cross_department_handoffs"] += (
            c.people[sender.user]["department"]
            != c.people[recipient.user]["department"]
        )

    def compile(self, slots):
        return [replace(s, activity=self.items[s.key].text) for s in slots]

    def project_for(self, slot):
        """A calendar's intended workspace is stable even if the record disappears."""
        if self.company.portfolio:
            return self.company.assets[self.items[slot.key].resources[0]].project
        return self.company.people[slot.user]["project"]

    def project_details(self, slot):
        if not self.company.portfolio:
            return {}
        pid = self.project_for(slot)
        profile = self.company.portfolio["employees"][slot.user]
        info = {"work_kind": self.metadata.get(slot.key, ("model_objective",))[0]}
        if pid in profile["assignments"]:
            project = self.company.portfolio["projects"][pid]
            info.update(
                project_title=project["title"],
                planned_stage=matrix.stage(project, slot.week),
                project_role=profile["assignments"][pid]["role"],
                deliverable=project["deliverable"],
            )
        return info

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
                project=self.project_for(s),
                **self.project_details(s),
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
            or meta.get("schedule_version")
            != (self.company.matrix_version if self.company.portfolio else VERSION)
            or (self.company.portfolio and not self._verify_portfolio(directory, meta))
            or meta.get("status") != "planned"
            or meta.get("industry") != self.company.industry
            or meta.get("seed") != self.company.seed
            or meta.get("resource_digest") != self.company.resource_digest
            or sha256((directory / "resources.json").read_bytes()).hexdigest()
            != meta["resource_digest"]
            or meta.get("entity_plan_digest") != self.entity_digest(slots)
            or not (directory / "entity_plan.jsonl").is_file()
            or sha256((directory / "entity_plan.jsonl").read_bytes()).hexdigest()
            != meta["entity_plan_digest"]
            or meta.get("calendar_digest") != self.digest(slots)
            or sha256((directory / "agenda.jsonl").read_bytes()).hexdigest()
            != meta["calendar_digest"]
        ):
            raise ValueError(
                "Reviewed agenda, work context, cohort, goals or project resources have changed"
            )

    def _verify_portfolio(self, directory, meta):
        from morpheus.enterprise.checkpoint import fingerprint

        path = directory / "portfolio.json"
        return path.is_file() and sha256(path.read_bytes()).hexdigest() == meta.get(
            "portfolio_digest"
        ) == fingerprint(self.company.portfolio)

    def context(self, slot):
        if slot.key in self.live:
            return self.live[slot.key]
        obj = self.items[slot.key]
        c = self.company
        meta = {"resources": [], **self.project_details(slot)}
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
            meta.update(
                handoff=obj.handoff,
                contact=obj.contact,
                side=obj.side,
                transfer=obj.transfer,
            )
        if obj.dependency:
            meta["dependency"] = obj.dependency
            if obj.primary:
                uid = obj.primary
                while uid in c.successors:
                    uid = c.successors[uid]
                if uid in meta["resources"]:
                    meta["primary"] = uid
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
            and slot.user in c.members[asset.project]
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
            and obj.transfer == "document"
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
                if obj.dependency:
                    text += " Leave the joint decision pending and complete independent work."
                    if (
                        obj.text.startswith(_REVISION)
                        and len(ctx["resources"]) == len(obj.resources)
                        and not ctx.get("working_copies")
                        and c.describe(slot.user, c.assets[obj.resources[0]]).get(
                            "may_edit_file"
                        )
                    ):
                        text += (
                            " The requested local document revision is independent "
                            "of that decision. Save the local observations and open "
                            "questions in the assigned document even when the other "
                            "department's evidence is unavailable. Do not assume "
                            "what the missing message would have said."
                        )
        if c.portfolio:
            key = slot.user, self.project_for(slot)
            # The first subsequent independent block in this project can
            # reconsider a missing exchange. No contact or delivery is invented.
            if not obj.handoff and (pending := self.pending.get(key)):
                earlier = next(
                    (row for row in pending if row["day"] < slot.ordinal), None
                )
                if earlier:
                    ctx["follow_up"] = earlier
                    text += (
                        f" An earlier joint review with @{earlier['contact']} is still open. "
                        "Check for the outstanding evidence and state what follow-up is needed. "
                        "Keep the joint conclusion open if evidence is missing."
                    )
                    self.pending[key] = tuple(row for row in pending if row != earlier)
        owner = (slot.user, self.project_for(slot)) if c.portfolio else slot.user
        first = (
            self.first_in_project.get((slot.user, slot.ordinal, self.project_for(slot)))
            if c.portfolio
            else self.first[slot.key[:3]]
        )
        if slot.key == first:
            previous = self.last_work.pop(owner, {})
            for uid, (day, old_revision) in reversed(previous.items()):
                asset = c.assets[uid]
                if (
                    day != slot.ordinal - 1
                    or not c.access(slot.user, asset).view
                    or (c.portfolio and asset.project != self.project_for(slot))
                ):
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
        if self.company.portfolio and obj.side == "review" and obj.dependency:
            review = review_evidence(events)
            # Follow-up uses only the reader's own mailbox observation. Citation
            # and verification of the sender's work remain post-run audit fields.
            if not review or not review["transfer_verified"]:
                key = slot.user, self.project_for(slot)
                self.pending[key] = (
                    *self.pending.get(key, ()),
                    dict(
                        day=slot.ordinal,
                        handoff=obj.handoff,
                        contact=obj.contact,
                        status="unopened"
                        if ctx.get("delivery")
                        else "missing_delivery",
                        **(
                            {"reference": ctx["delivery"]["reference"]}
                            if ctx.get("delivery")
                            else {}
                        ),
                    ),
                )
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
                receipt = dict(
                    reference=result["reference"],
                    resource=uid,
                    revision=result["revision"],
                    via=result["operation"],
                )
                if result["operation"] == "send_mail":
                    if result.get("delivery_id") != result["reference"]:
                        continue
                    message = next(
                        (
                            m
                            for m in reversed(self.company.mail.get(obj.contact, ()))
                            if m["reference"] == result["reference"]
                            and m["sender"] == slot.user
                            and m["resource"] == uid
                            and m["revision"] == result["revision"]
                        ),
                        None,
                    )
                    if message is None:
                        continue
                    body = message["message"]
                    if obj.transfer == "findings" and not body.strip():
                        continue
                    receipt["message_sha256"] = sha256(body.encode()).hexdigest()
                    if obj.dependency:
                        primary = ctx.get("primary")
                        if obj.dependency == "shared_evidence":
                            receipt["source_resource"] = primary
                            primary = original_primary(ctx)
                        receipt["source_observed"] = source_observed(
                            events,
                            primary,
                            result["reference"],
                            require_revision=obj.dependency == "shared_record",
                        )
                elif obj.transfer == "findings":
                    continue
                self.receipts[obj.handoff] = receipt
            if uid in ctx["resources"] and result.get("revision"):
                if asset.kind in ("file", "report", "article", "task"):
                    owner = (
                        (slot.user, asset.project)
                        if self.company.portfolio
                        else slot.user
                    )
                    self.last_work[owner][uid] = slot.ordinal, result["revision"]
