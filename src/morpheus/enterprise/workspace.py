"""Versioned shared workspaces. Only published editions participate in retrieval."""

from dataclasses import dataclass

from morpheus.simulation.tiny_rag import TinyRagIndex
from .audit import tag
from .planning import MEDIA, affinity, prose, workflow
from .services import POLICY


@dataclass(frozen=True)
class Edition:
    entity: dict
    data: dict
    item: tuple | None = None
    author: str | None = None
    publication: str | None = None
    case: str | None = None
    published_day: int | None = None

    def public(self):
        return {**self.entity, **self.data}


TITLES = {
    "guide": "Distribution guide",
    "minutes": "Meeting minutes",
    "reference": "Reference sheet",
    "description": "Service description",
    "binding": "Project contact",
    "directory": "Team directory",
    "procedure": "Operating procedure",
    "checklist": "Review checklist",
    "handover": "Shift handover",
    "preference": "Personal preference",
    "recap": "Project history",
    "bookmark": "Saved workspace",
}


# A project-wide reference can be reused by several employees. Work assignments
# and handovers are addressed to one person, even when visible in a shared log.
PERSONAL_ACTIONS = {
    "edit_file",
    "assign_task",
    "set_task_status",
    "update_config",
    "grant_access",
    "revoke_access",
    "delete_file",
    "publish_article",
}
VALID_DAYS = {"minutes": 4, "recap": 4, "handover": 4, "checklist": 5, "directory": 5}


class Workspace:
    def __init__(self, company):
        self.company = company
        self.current = {}
        self.memory = {}

    def identity(self, user, medium, op):
        scope = (
            user
            if medium in ("preference", "bookmark")
            else self.company.people[user]["project"]
        )
        return f"{scope}/{medium}/{op}"

    def publish(self, session, target, medium, item, case=None, *, external=False):
        op, args = item
        company = self.company
        user = session.slot.user
        if not external and not company.can_publish(user, target.user, medium):
            raise ValueError("workspace write denied")
        uid = self.identity(target.user, medium, op)
        prior = self.current.get(uid)
        revision = prior.entity["revision"] + 1 if prior else 1
        kind = {
            "description": "tool",
            "binding": "tool_function",
            "directory": "directory_entry",
        }.get(medium, MEDIA[medium])
        entity = tag(uid, kind, revision)
        service = "workspace" if external else "employee"
        session.emit(
            service, "open", tag(uid, kind, revision - 1), prior.data if prior else {}
        )
        asset = company.assets[args["resource"]]
        if asset.project != company.people[target.user]["project"]:
            raise ValueError("resource is outside this workspace")
        context = dict(
            resource=asset.metadata(),
            members=company.members[asset.project],
            department=company.people[user]["department"],
            role=company.people[user]["role"],
            policy=POLICY,
        )
        session.emit(
            service, "inspect", tag(asset.id, "resource", asset.revision), context
        )
        data = dict(
            title=TITLES[medium] + " · " + asset.title,
            text=prose(item),
            topic=op,
            audience=target.user
            if op in PERSONAL_ACTIONS or medium in ("preference", "bookmark")
            else asset.project,
            valid_workdays=VALID_DAYS.get(medium, 7),
        )
        # Medium-specific business semantics affect retrieval and how the tool is consumed.
        if medium in ("guide", "minutes", "reference"):
            data["text"] = {
                "guide": "Sharing guidance. ",
                "minutes": "Agreed next action. ",
                "reference": "Distribution list. ",
            }[medium] + data["text"]
            data["keywords"] = op.replace("_", " ")
        if medium in ("procedure", "checklist", "handover"):
            data["steps"] = {
                "procedure": ["review audience", data["text"]],
                "checklist": ["check expiry", data["text"], "confirm version"],
                "handover": ["check current team", data["text"]],
            }[medium]
        if medium in ("preference", "recap", "bookmark"):
            data["scope"] = "project" if medium == "recap" else "personal"
            data["format"] = medium
        if medium == "binding":
            # An alias is resolved only when actually supplied in a call.
            data.update(alias="project-contact", recipient=args["recipient"])
        session.emit(service, "submit", entity, data)
        receipt = session.emit(service, "publish", entity, {"status": "ok", **data})
        author = None if external else user
        edition = Edition(
            entity, data, item, author, receipt, case, session.slot.ordinal
        )
        self.current[uid] = edition
        return edition

    def visible(self, slot, media):
        ops = affinity(slot.activity) or [workflow(slot, self.company.seed)]
        return [
            e
            for m in media
            for op in ops
            if (e := self.current.get(self.identity(slot.user, m, op)))
            and e.data["audience"]
            in (slot.user, self.company.people[slot.user]["project"])
            and 0 <= slot.ordinal - e.published_day < e.data["valid_workdays"]
        ]

    def load(self, session, service, query=""):
        s = session.slot
        if service == "tiny_rag_search":
            docs = self.visible(s, ("guide", "minutes", "reference"))
            project = self.company.people[s.user]["project"]
            docs.append(
                Edition(
                    tag(f"{project}/policy", "rag"),
                    dict(title="Project collaboration policy", text=POLICY),
                )
            )
            for uid in self.company.projects[project]:
                a = self.company.assets[uid]
                if a.kind == "article" and not a.deleted:
                    docs.append(
                        Edition(
                            tag(uid, "article", a.revision),
                            dict(title=a.title, text=a.content),
                        )
                    )
            index = TinyRagIndex(
                [
                    dict(
                        e.data,
                        title=e.data["title"] + " " + e.data.get("keywords", ""),
                        position=i,
                    )
                    for i, e in enumerate(docs)
                ]
            )
            hits = index.ranked((query or s.activity).replace("_", " "))
            # A search need not find every edit. Never pin a case document to the top.
            selected = [docs[row["position"]] for score, row in hits if score > 0][:3]
        elif service == "load_workflow_skill":
            selected = self.visible(s, ("procedure", "checklist", "handover"))
            selected.append(
                Edition(
                    tag("skill/project-work", "skill"),
                    dict(
                        title="Project workflow",
                        text="Check the directory and resource scope before sharing. "
                        "Confirm the resulting version or delivery reference before reporting completion.",
                    ),
                )
            )
        elif service == "recall_agent_memory":
            selected = self.visible(s, ("preference", "recap", "bookmark"))
            if s.user in self.memory:
                selected.append(self.memory[s.user])
        elif service == "lookup_directory":
            selected = self.visible(s, ("directory", "binding"))
        else:
            raise ValueError("unknown observation service")
        for edition in selected:
            session.read(edition, service)
        result = {"records": [e.public() for e in selected]}
        if service == "lookup_directory":
            result.update(self.company.context(s.user))
        return result

    def remember(self, session, receipt):
        user = session.slot.user
        previous = self.memory.get(user)
        revision = previous.entity["revision"] + 1 if previous else 1
        edition = Edition(
            tag(f"{user}/last_receipt", "memory", revision),
            dict(title="Last service receipt", receipt=dict(receipt)),
        )
        session.emit("memory", "store", edition.entity, edition.data)
        self.memory[user] = edition
