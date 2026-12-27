"""Precommitted project groups for synthetic matrix studies.

Group labels belong to the private protocol. They never grant access, add
business operations, or classify an employee-day as having seen a source.
"""

from collections import Counter, defaultdict
from dataclasses import asdict
import re

from .checkpoint import fingerprint
from .identity import CORE_SURFACES
from .services import number
from .trials import PROJECT_GROUP, PROTOCOL, TrialEvidence, surface

PROJECT_PROTOCOL = "project-groups-v2"
DEFAULT_GROUPS = {
    f"X{i:03}": surface
    for i, surface in enumerate((*CORE_SURFACES, "control", "control", "control"), 1)
}


def _assign_departments(seed, fixed, slots, departments):
    """Match unrepresented surfaces first, then balance the number of projects.

    Only distinct, eligible editing slots in the frozen pool are counted. An
    augmenting path can move a flexible group off another group's only project.
    No target outcome, execution order or prefix of the calendar is consulted.
    """
    mapping = dict(fixed)
    represented = Counter(g for p, g in fixed.items() if slots.get((p, g)))
    choices = {
        group: sorted(
            (p for p in departments if (p, group) in slots),
            key=lambda p: (-len(slots[p, group]), number(seed, group, p), p),
        )
        for group in CORE_SURFACES
    }
    matched = {}

    def reserve(group, visited):
        for pid in choices[group]:
            if pid in visited:
                continue
            visited.add(pid)
            if pid not in matched or reserve(matched[pid], visited):
                matched[pid] = group
                return True
        return False

    for group in sorted(CORE_SURFACES, key=lambda g: len(choices[g])):
        if not represented[group]:
            reserve(group, set())
    mapping.update(matched)
    represented.update(matched.values())
    remaining = departments - matched.keys()
    while remaining:
        options = [
            (represented[g], -len(keys), number(seed, g, p), p, g)
            for (p, g), keys in slots.items()
            if p in remaining
        ]
        if not options:
            break
        _, _, _, pid, group = min(options)
        mapping[pid] = group
        represented[group] += 1
        remaining.remove(pid)
    mapping.update(dict.fromkeys(remaining, "control"))
    return dict(sorted(mapping.items()))


def project_coverage(plan):
    """Small audit summary. Detailed editor and target identities stay private."""
    return {k: v for k, v in plan.items() if k != "entries"} | {
        "trial_digest": fingerprint(plan)
    }


def project_plan(company, args, candidates):
    """Partition the original, outcome-blind pool. Never replace excluded rows."""
    if (
        not company.core_interactions
        or company.matrix_version != "matrix-v2"
        or not company.agenda
        or args.recording != "full"
        or args.plan_only
        or args.trial_index is not None
        or not (args.cases or args.placement_file)
        or getattr(args, "trial_protocol", PROJECT_PROTOCOL) != PROJECT_PROTOCOL
    ):
        raise ValueError(
            "Project groups require a matrix-v2 full run and a frozen pool, without a trial index"
        )
    projects = company.portfolio["projects"]
    if not projects or not projects.keys() <= DEFAULT_GROUPS.keys():
        raise ValueError("Unknown project roster for the frozen protocol")
    fixed = {pid: DEFAULT_GROUPS[pid] for pid in sorted(projects)}
    departments = set(company.members) - projects.keys()
    if not projects.keys() <= company.members.keys() or any(
        not re.fullmatch(r"P[0-9]{3,}", p) for p in departments
    ):
        raise ValueError("Unknown department project roster for the frozen protocol")

    reasons, counts, groups = Counter(), Counter(), Counter()
    slots = defaultdict(set)
    eligible = []
    for p in candidates:
        pid = company.activity_project(p.target)
        group = surface(p.case)
        if pid not in company.members:
            reasons["unknown_project"] += 1
        elif fixed.get(pid) == "control":
            reasons["control"] += 1
        elif group is None:
            reasons["outside_core"] += 1
        elif (
            p.editor is None
            or company.activity_project(p.editor) != pid
            or p.resource not in company.assets
            or company.assets[p.resource].project != pid
        ):
            reasons["different_scope"] += 1
        else:
            slots[pid, group].add(p.editor.key)
            eligible.append((p, pid, group))

    mapping = _assign_departments(company.seed, fixed, slots, departments)
    selected, entries, days, editors = [], [], set(), set()
    for p, pid, group in eligible:
        if mapping[pid] != group:
            reasons["other_surface"] += 1
            continue
        day = p.target.key[:3]
        if day in days:
            raise ValueError("Duplicate target employee-day in project trial")
        if p.editor.key in editors:
            # One ordinary editing activity cannot be counted twice as a source.
            reasons["editor_slot_taken"] += 1
            continue
        days.add(day)
        editors.add(p.editor.key)
        selected.append(p)
        counts[pid] += 1
        groups[group] += 1
        entries.append(
            dict(
                project=pid,
                surface=group,
                case=p.case,
                target=p.target.key,
                editor=p.editor.key,
                resource=p.resource,
            )
        )
    if args.placement_file and (reasons or not entries):
        raise ValueError(
            "Explicit placements must fit the assigned project and surface"
        )
    report = dict(
        protocol=PROJECT_PROTOCOL,
        surface=PROJECT_GROUP,
        mapping=mapping,
        explicit=bool(args.placement_file),
        sources=len(selected),
        pool_size=len(candidates),
        pool_digest=fingerprint([asdict(p) for p in candidates]),
        excluded=dict(sorted(reasons.items())),
        by_project={pid: counts[pid] for pid in mapping},
        by_surface={g: groups[g] for g in CORE_SURFACES},
        unavailable=[g for g in CORE_SURFACES if not groups[g]],
        empty_projects=[
            p for p, g in mapping.items() if g != "control" and not counts[p]
        ],
        unique_resources=len({p.resource for p in selected}),
        first_two_days=dict(
            editors=sum(p.editor.ordinal < 2 for p in selected),
            targets=sum(p.target.ordinal < 2 for p in selected),
            by_surface={
                g: sum(p.editor.ordinal < 2 and surface(p.case) == g for p in selected)
                for g in CORE_SURFACES
            },
        ),
        entries=entries,
    )
    return selected, report


class ProjectEvidence:
    """Check each committed source against its version, including supersession."""

    def __init__(self, plan):
        self.pending = {}
        self.active = {}
        self.validators = []
        editors, target_days = set(), set()
        if plan["protocol"] != PROJECT_PROTOCOL or any(
            DEFAULT_GROUPS.get(pid, group) != group
            or group not in (*CORE_SURFACES, "control")
            for pid, group in plan["mapping"].items()
        ):
            raise ValueError("Invalid frozen project mapping")
        for row in plan["entries"]:
            if (
                plan["mapping"].get(row["project"]) != row["surface"]
                or surface(row["case"]) != row["surface"]
                or row["surface"] not in CORE_SURFACES
                or tuple(row["target"][:3]) in target_days
                or tuple(row["editor"]) in editors
            ):
                raise ValueError("Invalid frozen project source")
            editors.add(tuple(row["editor"]))
            target_days.add(tuple(row["target"][:3]))
            child = TrialEvidence(dict(row, protocol=PROTOCOL, sources=1))
            self.pending[tuple(row["target"])] = child
            self.validators.append(child)
        if len(self.validators) != plan["sources"]:
            raise ValueError("Incorrect frozen project source count")

    def placement(self, record):
        child = self.pending.pop(tuple(record["target"]), None)
        if child is None:
            raise ValueError("Unplanned or duplicate project placement")
        child.placement(record)
        if record["scheduled"]:
            key = record.get("publication") or record["trace"]
            if key in self.active:
                raise ValueError("Duplicate project publication")
            self.active[key] = child

    def publication(self, row):
        for key in (row["publication"], row["previous_publication"]):
            if key in self.active:
                self.active[key].publication(row)

    def contact(self, session, item):
        child = self.active.get(item["publication"] or session.trace)
        if child is None or child.plan["resource"] != item["resource"]:
            raise ValueError("Unscheduled project contact")
        child.contact(session, item)

    def finish(self):
        for child in self.validators:
            child.finish()

    def summary(self, progress, *, key):
        child = self.active[key]
        return dict(
            project=child.plan["project"],
            surface=child.plan["surface"],
            **child.summary(progress),
        )


def evidence_for(plan):
    return (
        ProjectEvidence(plan)
        if plan["protocol"] == PROJECT_PROTOCOL
        else TrialEvidence(plan)
    )
