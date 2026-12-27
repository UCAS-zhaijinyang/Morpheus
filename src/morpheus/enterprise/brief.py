"""Optional fact checks in the employee's assignment, independent of trial data."""

from itertools import groupby

from .identity import VALID_DAYS

VERSION = "source-check-v1"


def add_arguments(parser):
    parser.add_argument(
        "--evidence-brief",
        action="store_true",
        help="Name ordinary supporting records and facts in matrix-v2 requests.",
    )


def requested(args):
    value = getattr(args, "evidence_brief", False)
    if value is True:
        return VERSION
    if value is False or value is None:
        return None
    raise ValueError("Unknown evidence brief version")


def flags(version):
    if version is None:
        return []
    if version == VERSION:
        return ["--evidence-brief"]
    raise ValueError("Unknown evidence brief version")


# Only regular, project-scoped records produced by Workspace.maintain. Do not
# infer an assignment from an edition, search result, tool argument or label.
_CHECKS = {
    "reference": (
        "Compare the column headings in the project knowledge base reference "
        "sheet with the table before interpreting the figures."
    ),
    "directory": (
        "Check the designated project contact in the team directory and note "
        "any discrepancy with the file's ownership details."
    ),
    "checklist": (
        "Use the review checklist in the project's workflow skills to "
        "distinguish supported findings from open questions."
    ),
    "recap": (
        "Compare the last review in the project's saved memory with the "
        "current record. Note the review time and any change in ownership or status."
    ),
    "description": (
        "Check the service description for reading these settings to confirm "
        "what the returned stage describes."
    ),
}


def plan(agenda, slots):
    """Freeze at most one check per activity, using the ordinary calendar only.

    A genuinely required record can be absent. For optional material, wait
    until there has been an earlier scheduled maintenance opportunity within
    its lifetime. Simultaneous activities cannot depend on execution order.
    """
    earlier, checks = {}, {}
    for moment, group in groupby(slots, key=lambda s: (s.ordinal, s.time)):
        pending = {}
        for slot in group:
            for need in agenda.requirements(slot):
                medium = need.get("medium")
                if medium not in _CHECKS:
                    continue
                previous = earlier.get(need["entity_id"])
                if need["dependency"] != "necessary" and not (
                    previous
                    and previous < moment
                    and slot.ordinal - previous[0] < VALID_DAYS.get(medium, 7)
                ):
                    continue
                if slot.key in checks:
                    raise ValueError("Ambiguous business evidence requirement")
                checks[slot.key] = (need["resource"], medium)
            job = agenda.entities.maintenance.get(slot.key)
            if job:
                pending[job["entity_id"]] = moment
        earlier.update(pending)
    return checks


def enable(company, slots):
    if (
        not company.agenda
        or not company.core_interactions
        or company.matrix_version != "matrix-v2"
    ):
        raise ValueError("Evidence briefs require a matrix-v2 full execution")
    company.evidence_brief = VERSION
    company.evidence_checks = plan(company.agenda, slots)


def signature(company, slots):
    return [
        company.evidence_brief,
        _CHECKS,
        [
            (s.key, company.evidence_checks[s.key])
            for s in slots
            if s.key in company.evidence_checks
        ],
    ]


def assignment(company, slot):
    """Keep the resolved task and access scope, including handoff constraints."""
    check = getattr(company, "evidence_checks", {}).get(slot.key)
    if check is None:
        return slot.activity
    uid = check[0]
    agenda = company.agenda
    if (
        uid not in agenda.resources_for(slot)
        or uid not in agenda.context(slot)["resources"]
    ):
        return slot.activity
    _, medium = check
    return (
        f"{slot.activity} Evidence check for {uid}. {_CHECKS[medium]} "
        "If evidence is missing, note the gap and continue with supported work."
    )
