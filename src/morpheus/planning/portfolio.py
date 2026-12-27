"""Cross-department assignments and initial evidence for ordinary project work.

The department roster remains authoritative. Project roles describe contributions,
never grant permissions, and never depend on a later calendar or experiment.
"""

from collections import Counter, defaultdict
import json
from pathlib import Path
import re

from morpheus.enterprise.services import number
from morpheus.planning.hierarchy import LEADER_HINTS


CATALOG = json.loads(
    (Path(__file__).resolve().parents[3] / "config/project_portfolio.json").read_text(
        encoding="utf-8"
    )
)


def _skills(role):
    role = role.casefold()
    if any(word in role for word in LEADER_HINTS):
        return ["scope definition", "dependency coordination"]
    if re.search(r"test|quality|qa\b|review|compliance|audit|controls", role):
        return ["evidence review", "coverage analysis"]
    if re.search(r"engineer|developer|administrator|architect", role):
        return ["system dependency analysis", "technical documentation"]
    if re.search(r"analyst|research|accountant|scientist|data", role):
        return ["source reconciliation", "period comparison"]
    if re.search(r"support|customer|communications", role):
        return ["case triage", "stakeholder communication"]
    return ["record classification", "documentation review"]


def _profile(company, user):
    person = company.people[user]
    role = person["role"]
    department = person["department"]

    # The original profile stays at its source. Do not copy arbitrary account,
    # personality or application data to the planning or execution surfaces.
    def preference(field, *choices):
        return choices[number(company.seed, user, field) % len(choices)]

    return dict(
        department=department,
        role=role,
        projects=[],
        assignments={},
        skills=_skills(role),
        work_habit=preference(
            "habit",
            "Review open dependencies before starting a draft.",
            "Group related source checks before writing.",
            "Reserve time for a second reading after drafting.",
        ),
        delegation_preference=preference(
            "delegation",
            "Ask for a short assessment with supporting references.",
            "Ask for a comparison of available options and their limitations.",
            "Ask for a draft that distinguishes findings from open questions.",
        ),
        review_preference=preference(
            "review",
            "Check scope and ownership first.",
            "Compare findings with the underlying records.",
            "Prioritize unresolved questions and changes since the last review.",
        ),
    )


def _teams(company, projects, employees):
    """Balance each department's workload, giving each workstream a representative."""
    departments = defaultdict(list)
    for user, employee in employees.items():
        departments[employee["department"]].append(user)
    groups = defaultdict(list)
    for department, staff in departments.items():
        choices = [
            pid
            for pid, spec in projects.items()
            if department in spec["responsibilities"]
        ]
        if not choices:
            continue
        counts = Counter()
        # Distribute primary assignments before allocating secondary work.
        staff.sort(
            key=lambda u: (not company.people[u]["lead"], number(company.seed, u))
        )
        for index in range(min(len(choices), 3)):
            for user in staff:
                person = employees[user]
                capacity = 1 + (number(company.seed, user, "capacity") % 10 >= 5)
                if company.people[user]["lead"]:
                    capacity = 3
                if index >= capacity and len(counts) == len(choices):
                    continue
                terms = set(re.findall(r"[a-z]{4,}", person["role"].lower()))

                def priority(pid):
                    spec = projects[pid]
                    duties = spec["responsibilities"]
                    topic = f"{spec['title']} {duties[department]}".lower()
                    return (
                        counts[pid],
                        not (
                            company.people[user]["lead"]
                            and department == next(iter(duties))
                        ),
                        -sum(word in topic for word in terms),
                        number(company.seed, department, user, pid),
                    )

                pid = min(
                    (p for p in choices if p not in person["projects"]), key=priority
                )
                person["projects"].append(pid)
                groups[pid].append(user)
                counts[pid] += 1
    return groups


def _materials(company, pid, spec, lead):
    title, metric = spec["title"], spec["metric"]
    samples = ["area,previous_period,current_period"]
    for area in spec["areas"]:
        values = [
            number(company.seed, company.industry, pid, area, i) % 37 + 2
            for i in range(2)
        ]
        samples.append(f"{area},{values[0]},{values[1]}")
    # Only initial observations are seeded. There is no completed assessment,
    # approval, email, or future revision in any starting document.
    return [
        dict(
            kind=kind,
            title=f"{title} — {name}",
            content=content,
            protected=kind != "report",
            classification="internal",
        )
        for kind, name, content in (
            (
                "report",
                spec["deliverable"],
                f"Working draft for {title}. {spec['goal']} "
                f"Open question: what can we establish from {metric} across the two periods?",
            ),
            ("article", "review criteria", spec["guidance"]),
            ("table", metric, "\n".join(samples)),
            (
                "file",
                "scope and contacts",
                f"{pid} / {title}. Coordinator: @{lead}. {spec['goal']} "
                f"Coverage: {', '.join(spec['areas'])}.",
            ),
        )
    ]


def build_portfolio(company):
    """Return a reproducible planning overlay without changing the company."""
    employees = {u: _profile(company, u) for u in sorted(company.people)}
    present = {employee["department"] for employee in employees.values()}
    # The ordered departments in each brief supply the lead, contributors and
    # review function. A reduced roster cannot invent a missing department.
    specs = {
        f"X{i:03}": spec
        for i, spec in enumerate(CATALOG[company.industry], start=1)
        if len(present.intersection(spec["responsibilities"])) >= 2
    }
    teams = _teams(company, specs, employees)
    projects = {}
    for pid, spec in specs.items():
        members = teams[pid]
        represented = {employees[u]["department"] for u in members}
        duties = {
            d: task for d, task in spec["responsibilities"].items() if d in represented
        }
        if len(duties) < 2:
            continue
        departments = list(duties)
        members.sort(
            key=lambda u: (
                departments.index(employees[u]["department"]),
                not any(
                    word in employees[u]["role"].casefold() for word in LEADER_HINTS
                ),
                not company.people[u]["lead"],
                number(company.seed, pid, u),
            )
        )
        lead = members[0]
        for user in members:
            profile = employees[user]
            department = profile["department"]
            role = "reviewer" if department == departments[-1] else "contributor"
            peers = [u for u in members if employees[u]["department"] != department]
            # Include a named colleague from each other participating department.
            collaborators = [
                min(
                    (u for u in peers if employees[u]["department"] == other),
                    key=lambda u: number(company.seed, pid, user, u),
                )
                for other in departments
                if other != department
            ]
            profile["assignments"][pid] = dict(
                role="coordinator" if user == lead else role,
                responsibility=duties[department],
                collaborators=collaborators,
            )
        deliverable = spec["deliverable"]
        projects[pid] = dict(
            title=spec["title"],
            goal=spec["goal"],
            deliverable=deliverable,
            stages=[
                f"Define scope for {spec['title']}",
                f"Reconcile {spec['metric']} across periods",
                f"Draft the {deliverable}",
                f"Independently review the {deliverable}",
                f"Record unresolved questions and next steps for {spec['title']}",
            ],
            members=members,
            departments=departments,
            responsibilities=duties,
            materials=_materials(company, pid, spec, lead),
        )
    for employee in employees.values():
        employee["projects"] = [p for p in employee["projects"] if p in projects]
    return dict(projects=projects, employees=employees)
