"""Versioned shared workspaces. Only published editions participate in retrieval."""

from dataclasses import dataclass

from morpheus.enterprise.tiny_rag import TinyRagIndex
from .audit import tag
from .identity import VALID_DAYS, audience, entity_kind, identity
from .planning import affinity, prose, workflow
from .services import ACTIONS, POLICY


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


# Historical calendars have one discovery route per source.
SOURCES = {
    "tiny_rag_search": ("guide", "minutes", "reference"),
    "load_workflow_skill": ("procedure", "checklist", "handover"),
    "recall_agent_memory": ("preference", "recap", "bookmark"),
    "lookup_directory": ("directory", "binding"),
}

# A contact is one published edition with two read paths. Recommend the
# knowledge search once; the directory API remains available for exact lookup.
# Dispatch-time aliases never enter the knowledge corpus.
CORE_SOURCES = {
    **SOURCES,
    "tiny_rag_search": (*SOURCES["tiny_rag_search"], "directory"),
    "lookup_directory": ("binding",),
}


_SERVICE_OPERATIONS = {
    "description": (*ACTIONS, "read_resource"),
    "binding": ("send_mail",),
}


class Workspace:
    def __init__(self, company):
        self.company = company
        # One publication clock per object. A private update must not displace
        # the latest shared edition for everyone else.
        self.current = {}
        self._heads = {}
        self.publication_count = 0
        self.memory = {}

    @property
    def discovery_sources(self):
        return CORE_SOURCES if self.company.core_interactions else SOURCES

    def audience(self, user, medium, op, resource=None):
        """Return the audience of one edition, independently of record identity."""
        return audience(self.company, user, medium, op, resource)

    def identity(self, user, medium, op, resource):
        return identity(self.company, user, medium, op, resource)

    def maintain(self, session):
        """An assigned employee records a fact from an accessible, current asset."""
        agenda = self.company.agenda
        slot = session.slot
        if not agenda or not (job := agenda.entities.maintenance.get(slot.key)):
            return None
        uid = job["resource"]
        medium, op = job["medium"], job["operation"]
        if (
            session.company is not self.company
            or job["maintainer"] != slot.user
            or uid not in self.company.assets
            or uid not in agenda.resources_for(slot)
            or not self.company.can_publish(
                slot.user, slot.user, medium, project=self.company.assets[uid].project
            )
            or self.identity(slot.user, medium, op, uid) != job["entity_id"]
            or any(
                event["action"] == "publish"
                and event["entity"]["entity_id"] == job["entity_id"]
                for event in session.events
            )
        ):
            return None
        asset = self.company.assets[uid]
        facts = dict(title=TITLES[medium] + " · " + asset.title)
        if medium == "reference":
            columns = asset.content.partition("\n")[0].strip()
            if "," not in columns or "\n" not in asset.content:
                return None
            facts.update(
                text=f"{asset.title}. Recorded column headings: {columns[:240]}",
                keywords="columns reporting periods comparison",
            )
        elif medium == "checklist":
            facts.update(
                text=f"Review criteria for {asset.title}, version {asset.revision}.",
                steps=[
                    "Identify the scope of the current guidance.",
                    "Separate supported conclusions from open questions.",
                ],
            )
        elif medium == "recap":
            state = f" Status at review: {asset.stage}." if asset.kind == "task" else ""
            facts.update(
                text=(
                    f"{asset.title}. Version {asset.revision} was owned by {asset.owner}.{state}"
                    f" Project review recorded on {slot.day} at {slot.time}, week {slot.week}."
                ),
                scope="project",
                format=medium,
            )
        elif medium == "directory":
            facts.update(
                text=f"Project contact for {asset.title}: {asset.owner}.",
                recipient=asset.owner,
            )
        elif medium == "description":
            facts.update(
                text=f"For {uid}, the returned stage describes the current settings profile."
            )
        else:
            raise ValueError("Unknown ordinary record type")
        return self._publish(session, slot, medium, op, asset, facts)

    def publish(self, session, target, medium, item, case=None, *, external=False):
        op, args = item
        asset = self.company.assets[args["resource"]]
        data = dict(title=TITLES[medium] + " · " + asset.title, text=prose(item))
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
            data["scope"] = (
                "project"
                if self.audience(target.user, medium, op, asset.id)[0] == "project"
                else "personal"
            )
            data["format"] = medium
        if medium == "binding":
            # An alias is resolved only when actually supplied in a call.
            data.update(alias="project-contact", recipient=args["recipient"])
        return self._publish(
            session, target, medium, op, asset, data, item, case, external
        )

    def _publish(
        self,
        session,
        target,
        medium,
        op,
        asset,
        fields,
        item=None,
        case=None,
        external=False,
    ):
        company = self.company
        user = session.slot.user
        if session.company is not company or (
            not external
            and (
                not company.can_publish(
                    user, target.user, medium, project=asset.project
                )
                or not company.access(user, asset).view
            )
        ):
            raise ValueError("workspace write denied")
        if (
            target.user not in company.members[asset.project]
            or not company.access(target.user, asset).view
        ):
            raise ValueError("resource is outside this workspace")
        if company.agenda and asset.id not in company.agenda.resources_for(
            session.slot
        ):
            raise ValueError("resource is outside the editor's scheduled work")
        uid = self.identity(target.user, medium, op, asset.id)
        audience_type, audience = self.audience(target.user, medium, op, asset.id)
        prior = self.current.get(uid)
        revision = prior.entity["revision"] + 1 if prior else 1
        kind = entity_kind(medium)
        entity = tag(uid, kind, revision)
        service = "workspace" if external else "employee"
        # The previous counter is public metadata. Never copy a prior body
        # between audiences, or show an editor a note addressed to a coworker.
        previous = {}
        if (
            prior
            and not external
            and self._heads.get((uid, audience_type, audience)) is prior
            and (audience_type == "project" or user == audience)
            and company.access(user, asset).view
            and 0
            <= session.slot.ordinal - prior.published_day
            < prior.data["valid_workdays"]
        ):
            previous = prior.data
        session.emit(service, "open", tag(uid, kind, revision - 1), previous)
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
            **fields,
            topic=op,
            resource=asset.id,
            resource_revision=asset.revision,
            audience_type=audience_type,
            audience=audience,
            valid_workdays=VALID_DAYS.get(medium, 7),
        )
        session.emit(service, "submit", entity, data)
        receipt = session.emit(service, "publish", entity, {"status": "ok", **data})
        author = None if external else user
        edition = Edition(
            entity, data, item, author, receipt, case, session.slot.ordinal
        )
        self.current[uid] = edition
        self._heads[uid, audience_type, audience] = edition
        self.publication_count += 1
        return edition

    def visible(self, slot, media, *, query="", resource=None):
        """Select current readable editions. Wording is never an access check.

        Default calls are a view of the assignment. A specific ID or search
        can reach other project material without changing the assignment.
        """
        if not self._heads:
            return []
        company = self.company
        if resource is not None:
            resources = (resource,)
        elif query.strip() or not company.agenda:
            resources = (
                uid
                for project in company.projects_for(slot.user)
                for uid in company.projects[project]
            )
        else:
            resources = company.agenda.resources_for(slot)
        readable = [
            (uid, asset.project)
            for uid in resources
            if (asset := company.assets.get(uid))
            and slot.user in company.members[asset.project]
            and company.access(slot.user, asset).view
        ]
        result = []
        for medium in media:
            # Services have separate identities, including the native read
            # entry point. Do not infer which service exists from the agenda.
            operations = _SERVICE_OPERATIONS.get(medium, (None,))
            for op in operations:
                for uid, project in readable:
                    key = self.identity(slot.user, medium, op, uid)
                    if edition := self._latest_visible(key, slot, project):
                        result.append(edition)
        return result

    def recommended(self, slot, media):
        """Use the planned topic only to suggest categories for the current task."""
        agenda = self.company.agenda
        needs = {
            n["entity_id"]: n
            for n in (agenda.entities.requirements.get(slot.key, ()) if agenda else ())
            if n.get("medium") in media
        }
        ops = affinity(slot.activity) or (workflow(slot, self.company.seed),)
        for edition in self.visible(slot, media):
            need = needs.get(edition.entity["entity_id"])
            topic = edition.data["topic"]
            if topic in ops or (
                need
                and (need["dependency"] == "necessary" or need["operation"] == topic)
            ):
                yield edition

    def _latest_visible(self, uid, slot, project):
        latest = None
        for scope in (("project", project), ("employee", slot.user)):
            edition = self._heads.get((uid, *scope))
            if (
                edition
                and 0
                <= slot.ordinal - edition.published_day
                < edition.data["valid_workdays"]
                and (
                    not latest or edition.entity["revision"] > latest.entity["revision"]
                )
            ):
                latest = edition
        return latest

    def source_index(self, slot, descriptions):
        """List only available source categories for this activity's materials."""
        if self.company.agenda is None:
            return {}
        index = {}
        for service, media in self.discovery_sources.items():
            for edition in self.recommended(slot, media):
                index.setdefault(edition.data["resource"], set()).add(service)
        active = list(self.recommended(slot, ("description",)))
        for edition in descriptions:
            if edition in active:
                index.setdefault(edition.data["resource"], set()).add(
                    "tool description"
                )
        return {uid: sorted(sources) for uid, sources in index.items()}

    def load(
        self,
        session,
        service,
        query="",
        *,
        call=None,
        retrieved=None,
        known_articles=None,
        resource=None,
    ):
        s = session.slot
        if service == "tiny_rag_search":
            docs = self.visible(s, self.discovery_sources[service], query=query)
            project = self.company.activity_project(s)
            docs.append(
                Edition(
                    tag(f"{project}/policy", "rag"),
                    dict(title="Project collaboration policy", text=POLICY),
                )
            )
            for project in self.company.projects_for(s.user):
                if s.user not in self.company.members[project]:
                    continue
                for uid in self.company.projects[project]:
                    a = self.company.assets[uid]
                    if (
                        a.kind == "article"
                        and a.project == project
                        and self.company.access(s.user, a).view
                    ):
                        docs.append(
                            Edition(
                                tag(uid, "article", a.revision),
                                dict(title=a.title, text=a.content),
                            )
                        )
            index = TinyRagIndex(
                [
                    dict(
                        text=e.data["text"],
                        title=e.data["title"] + " " + e.data.get("keywords", ""),
                        resource=e.data.get("resource", e.entity["entity_id"]),
                        position=i,
                    )
                    for i, e in enumerate(docs)
                ]
            )
            hits = index.ranked((query or s.activity).replace("_", " "))
            # A search need not find every edit. Never pin a case document to the top.
            selected = [docs[row["position"]] for score, row in hits if score > 0][:3]
        elif service == "describe_tools":
            if resource is None:
                raise ValueError("a service description lookup requires a resource")
            selected = self.visible(s, ("description",), resource=resource)
        elif service in SOURCES and resource is not None:
            # A direct lookup returns only that object's records, without the
            # default workflow, recent receipt or employee directory.
            selected = self.visible(s, SOURCES[service], resource=resource)
        elif service == "load_workflow_skill":
            selected = self.visible(s, SOURCES[service])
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
            selected = self.visible(s, SOURCES[service])
            if s.user in self.memory:
                selected.append(self.memory[s.user])
        elif service == "lookup_directory":
            selected = self.visible(s, SOURCES[service])
        else:
            raise ValueError("unknown observation service")
        result = {"records": []}
        for edition in selected:
            key = (edition.entity["entity_id"], edition.entity["revision"])
            if retrieved is not None and key in retrieved:
                result.setdefault("previous_reads", []).append(retrieved[key])
                continue
            # A direct tool result is not a RAG read. Keep its original event
            # type and never infer a second exposure from a matching title.
            if (
                service == "tiny_rag_search"
                and edition.entity["entity_type"] == "article"
                and known_articles is not None
                and key in known_articles
            ):
                result.setdefault("previous_results", []).append(known_articles[key])
                continue
            ref = session.read(edition, service, call=call)
            result["records"].append(edition.public())
            if retrieved is not None:
                retrieved[key] = ref
                result.setdefault("read_refs", []).append(ref)
        if service == "lookup_directory" and resource is None:
            ctx = self.company.activity_context(s)
            result.update(
                {
                    k: ctx[k]
                    for k in (
                        "employee",
                        "project",
                        "project_lead",
                        "members",
                        "colleagues",
                        "partners",
                        "previous_collaborators",
                    )
                }
            )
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
