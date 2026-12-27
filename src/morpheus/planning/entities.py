"""Business dependencies frozen before placement and resolved against live publications.

Plan records contain no revision, answer, receipt, intervention or inferred author.
Only primary work qualifies an employee to maintain a supporting record. References
and a newly attached file cannot turn an unrelated activity into maintenance.
"""

from dataclasses import dataclass
import re

from morpheus.enterprise.services import FILES, number
from morpheus.enterprise.identity import VALID_DAYS, entity_kind, identity


@dataclass(frozen=True)
class Source:
    medium: str
    operation: str
    purpose: str
    roles: str


# These are business record types. They do not select an experimental condition
# or a particular model tool. Each note is project-scoped and contains no action.
SOURCES = {
    "table": Source(
        "reference",
        "query_table",
        "reporting periods and column definitions",
        r"analyst|data|statistic|research",
    ),
    "article": Source(
        "checklist",
        "read_file",
        "review criteria and scope of the guidance",
        r"quality|audit|compliance|review|test",
    ),
    "report": Source(
        "recap",
        "read_file",
        "previous working revision and ownership",
        r"lead|manager|coordinator|analyst",
    ),
    "task": Source(
        "recap",
        "read_resource",
        "previously recorded owner and milestone status",
        r"coordinator|manager|lead|operations",
    ),
    "file": Source(
        "directory",
        "read_file",
        "responsible project contact",
        r"administrator|support|operations",
    ),
    "config": Source(
        "description",
        "read_resource",
        "scope of the settings returned by the service",
        r"engineer|administrator|operations",
    ),
}


def stewards(company, asset, source):
    """Select one representative per participating department for shared work."""
    team = company.members[asset.project]
    eligible = [
        u
        for u in team
        if company.can_publish(u, u, source.medium, project=asset.project)
        and company.access(u, asset).view
    ]
    shared = company.portfolio and asset.project in company.portfolio["projects"]

    def priority(user):
        person = company.people[user]
        job = ""
        if shared:
            profile = company.portfolio["employees"][user]
            job = profile.get("assignments", {}).get(asset.project, {}).get("role", "")
        return (
            bool(re.search(source.roles, person["role"], re.I)),
            bool(job and re.search(source.roles, job, re.I)),
            user == asset.owner,
            number(company.seed, asset.project, asset.id, source.medium, user),
        )

    representatives = {}
    for user in sorted(eligible, key=priority, reverse=True):
        representatives.setdefault(company.people[user]["department"], user)
        if not shared:
            break
    return list(representatives.values())


def steward(company, asset, source):
    return next(iter(stewards(company, asset, source)), None)


def supporting_record(company, uid):
    asset = company.assets[uid]
    source = SOURCES.get(asset.kind)
    if not source:
        return None
    if (
        company.portfolio
        and source.medium == "reference"
        and ("," not in asset.content.partition("\n")[0] or "\n" not in asset.content)
    ):
        # A title-only legacy inventory entry has no column definitions to
        # maintain. It remains available for ordinary reads.
        return None
    editors = stewards(company, asset, source)
    if not editors:
        return None
    user = editors[0]
    return dict(
        entity_type=entity_kind(source.medium),
        entity_id=identity(company, user, source.medium, source.operation, uid),
        resource=uid,
        maintainer=user,
        medium=source.medium,
        operation=source.operation,
        purpose=source.purpose,
        **({"maintainers": editors} if len(editors) > 1 else {}),
    )


CONTACT = Source(
    "binding",
    "send_mail",
    "project contact resolution when an alias is used",
    r"administrator|operations|engineer",
)


def _needs_history(text):
    return bool(
        re.search(
            r"\b(?:prior|previous|historical|history|earlier|last recorded)\b|历史|此前|上次",
            text,
            re.I,
        )
    )


class EntityPlan:
    def __init__(self, company, slots, originals, coordinated):
        self.requirements = {}
        self.maintenance = {}
        self.comparisons = {}
        self.catalog = {}
        self._stewards = {}
        self.inventory = {}
        contact_owners = {}
        self._org = company.industry
        reserved = set()
        recorded_times = set()
        reviews, reviewer_days = {}, set()
        for slot in slots:
            objective = originals[slot.key]
            assignment = coordinated[slot.key]
            uid = objective.resources[0]
            rows = []
            for position, key in enumerate(objective.resources):
                ref = company.assets[key]
                rows.append(
                    dict(
                        entity_type="resource",
                        entity_id=key,
                        resource=key,
                        maintainer=ref.owner,
                        dependency="optional" if position else "necessary",
                        purpose="supporting material"
                        if position
                        else "primary business record",
                    )
                )
            if uid not in self.catalog:
                self.catalog[uid] = supporting_record(company, uid)
            record = self.catalog[uid]
            if slot.user not in company.members[company.assets[uid].project]:
                # A company-visible article does not share its project's checklist.
                record = None
            if record:
                # Each representative may contribute once a week, on separate
                # shifts. No publication is inferred from a planned assignment.
                period = (slot.week, record["entity_id"])
                duty = (*period, slot.user)
                moment = (slot.ordinal, slot.time, record["entity_id"])
                editors = record.get("maintainers", (record["maintainer"],))
                if (
                    slot.user in editors
                    and duty not in reserved
                    and moment not in recorded_times
                ):
                    self.maintenance[slot.key] = dict(record, maintainer=slot.user)
                    reserved.add(duty)
                    recorded_times.add(moment)
                    if record["medium"] == "recap" and not assignment.handoff:
                        reviews[period] = slot
                elif record["maintainer"] != slot.user or len(editors) > 1:
                    dependency = "optional"
                    detail = {}
                    if record["medium"] == "description":
                        dependency = "environment"
                    elif record["medium"] == "recap" and _needs_history(objective.text):
                        dependency = "necessary"
                    elif (
                        period in reviews
                        and slot.user != reviews[period].user
                        and not assignment.handoff
                        and (slot.user, slot.ordinal) not in reviewer_days
                        and 0
                        < slot.ordinal - reviews[period].ordinal
                        < VALID_DAYS["recap"]
                        and re.search(
                            r"\b(?:handover|status|milestone|update|summary|ownership)\b|交接|进度|里程碑|摘要|负责人",
                            objective.text,
                            re.I,
                        )
                    ):
                        # One independent follow-up per review, without promising
                        # the scheduled publication will exist or survive until then.
                        source = reviews.pop(period)
                        reviewer_days.add((slot.user, slot.ordinal))
                        fields = (
                            "owner and status"
                            if company.assets[uid].kind == "task"
                            else "version and owner"
                        )
                        self.comparisons[slot.key] = (
                            f" Compare the {fields} recorded at {source.day}'s "
                            f"{source.time} project review with the current record. "
                            "Identify any change or say which evidence is missing."
                        )
                        detail["review_of"] = source.key
                        dependency = "necessary"
                    need = dict(record, dependency=dependency, **detail)
                    need.pop("maintainers", None)
                    rows.append(need)
            # Declared capabilities are possibilities, not prescribed calls. For
            # mail the delivered reference can differ from the primary record.
            rows.append(self._capability("read_resource", uid))
            if assignment.side == "send" and assignment.transfer == "findings":
                attachment = assignment.resources[0]
                rows.append(self._capability("send_mail", attachment))
                # A contact mapping only runs if an actual call uses the alias.
                # It remains a possibility even when no mapping was published.
                if company.assets[attachment].kind in FILES:
                    if attachment not in contact_owners:
                        contact_owners[attachment] = steward(
                            company, company.assets[attachment], CONTACT
                        )
                    rows.append(
                        dict(
                            entity_type="tool_function",
                            entity_id=identity(
                                company, slot.user, "binding", "send_mail", attachment
                            ),
                            resource=attachment,
                            dependency="environment",
                            maintainer=contact_owners[attachment],
                            purpose=CONTACT.purpose,
                            medium="binding",
                            operation="send_mail",
                        )
                    )
            elif assignment.side == "review" and assignment.transfer == "findings":
                rows.append(self._capability("read_inbox", None))
            for row in rows:
                if row.get("maintainer"):
                    self._stewards.setdefault(
                        row["entity_id"], self._responsibility(row)
                    )
            if record:
                responsibility = self._stewards.setdefault(
                    record["entity_id"], self._responsibility(record)
                )
                if "maintainers" in record:
                    responsibility["maintainers"] = record["maintainers"]
            self.requirements[slot.key] = tuple(
                dict(row, relation="REQUIRES", employee_id=slot.user) for row in rows
            )
        if company.core_interactions:
            self._trim_placeholders()

    def _trim_placeholders(self):
        """Drop optional entries that have no planned publisher in this horizon.

        A scheduled edit can have a later, unplanned reader. A required source
        without a publisher is an evidence gap. Neither should be discarded.
        This affects only the static overlay, never the company's live registry.
        """
        auxiliary = {uid for uid, row in self._stewards.items() if row.get("medium")}
        scheduled = {row["entity_id"] for row in self.maintenance.values()}
        required = {
            row["entity_id"]
            for needs in self.requirements.values()
            for row in needs
            if row.get("medium") and row["dependency"] == "necessary"
        }
        removed = auxiliary - scheduled - required
        self.inventory = dict(
            auxiliary_before=len(auxiliary),
            auxiliary_after=len(auxiliary - removed),
            omitted_placeholders=len(removed),
            scheduled_records=len(scheduled),
            required_without_scheduled_maintenance=len(required - scheduled),
        )
        for uid in removed:
            del self._stewards[uid]
        self.catalog = {
            key: row
            for key, row in self.catalog.items()
            if row and row["entity_id"] not in removed
        }
        for key, needs in self.requirements.items():
            self.requirements[key] = tuple(
                row for row in needs if row["entity_id"] not in removed
            )

    @staticmethod
    def _capability(service, uid):
        return dict(
            entity_type="tool",
            entity_id="tool/" + service,
            dependency="environment",
            resource=uid,
            purpose="available service",
            operation=service,
        )

    @staticmethod
    def _responsibility(record):
        return dict(
            relation="MAINTAINS",
            employee_id=record["maintainer"],
            **{
                k: record[k]
                for k in (
                    "entity_type",
                    "entity_id",
                    "resource",
                    "purpose",
                    "medium",
                    "operation",
                )
                if k in record
            },
        )

    def rows(self, slots):
        for owned in self._stewards.values():
            yield dict(organization_id=self._org, scope="roster", **owned)
        for slot in slots:
            for need in self.requirements[slot.key]:
                yield dict(
                    organization_id=self._org,
                    slot=slot.key,
                    ordinal=slot.ordinal,
                    time=slot.time,
                    **need,
                )
            if record := self.maintenance.get(slot.key):
                yield dict(
                    organization_id=self._org,
                    slot=slot.key,
                    ordinal=slot.ordinal,
                    time=slot.time,
                    scope="scheduled",
                    **self._responsibility(record),
                )
