"""Cross-functional work planned from roles and weekly commitments, before execution.

An archived calendar supplies the employee's business subjects, never an approval,
a result or a tool call. Native resource-bound drafts keep their own objectives.
"""

from collections import defaultdict
from dataclasses import replace

from morpheus.domain.calendar import DAYS
from morpheus.domain.schedule import diversify_day_times
from morpheus.enterprise.services import number

from .portfolio import build_portfolio

LEGACY_VERSION = "matrix-v1"
VERSION = "matrix-v2"
VERSIONS = (LEGACY_VERSION, VERSION)


def install(company, version=VERSION):
    """Add shared workspaces after departmental inputs so their IDs stay stable."""
    if company.portfolio is not None:
        raise ValueError("Project portfolio already installed")
    if version not in VERSIONS:
        raise ValueError("Unsupported matrix calendar version")
    portfolio = build_portfolio(company)
    if not portfolio["projects"] or any(
        not portfolio["employees"][user]["projects"] for user in company.people
    ):
        raise ValueError(
            "Matrix planning requires cross-department project memberships"
        )
    for pid, brief in portfolio["projects"].items():
        team = brief["members"]
        if (
            pid in company.members
            or len(team) != len(set(team))
            or len({company.people[u]["department"] for u in team}) < 2
            or set(team)
            != {u for u, p in portfolio["employees"].items() if pid in p["projects"]}
        ):
            raise ValueError("Inconsistent project roster")
        company.members[pid] = list(team)
        for material in brief["materials"]:
            company.add_project_resource(pid, material)
        brief["resources"] = list(company.projects[pid])
    company.portfolio = portfolio
    company.matrix_version = version


def stage(brief, week):
    stages = brief["stages"]
    return stages[min((week - 1) // 2, len(stages) - 1)]


def _materials(company, pid):
    return {company.assets[uid].kind: uid for uid in company.department_resources[pid]}


def _department_work(company, day):
    """Keep a weekly goal verbatim as scope, separate from feasible daily outputs."""
    from .agenda import business_terms, subject, words

    first = day[0]
    user, week = first.user, first.week
    goals = company.weekly_goals[week, user]
    home = company.people[user]["project"]
    files = _materials(company, home)
    weekday = DAYS.index(first.day)
    day_terms = words(" ".join(s.activity for s in day))
    # Ground the employee's own work in the meeting assignment. Do not silently
    # turn a plan to design a test into a status or configuration change.
    order = sorted(
        range(len(goals)),
        key=lambda i: (-len(words(goals[i]) & day_terms), (i - weekday) % len(goals)),
    )
    focus = order[0]
    scope = goals[focus]
    topic = max(
        (subject(s.activity, "") for s in day),
        key=lambda s: (len(business_terms(s) & business_terms(scope)), len(s)),
        default="",
    )
    briefs = (
        "Outline the work and identify the evidence needed for the first decision.",
        "Prepare a working draft and distinguish sources from assumptions.",
        "Compare the available evidence with the assignment and flag gaps.",
        "Review the outstanding questions and propose a practical next step.",
        "Summarize what can be supported for the weekly review and what remains open.",
    )
    # Prefer a named, readable project source when the calendar actually
    # mentions its subject. A department-level summary is the fallback.
    terms = business_terms(scope + " " + topic)
    records = [
        company.assets[uid]
        for uid in company.projects[home]
        if uid not in company.department_resources[home]
        and company.access(user, company.assets[uid]).view
        and terms & business_terms(company.assets[uid].title)
    ]
    primary = max(
        records,
        key=lambda a: (
            len(terms & business_terms(a.title)),
            number(company.seed, user, week, weekday, a.id),
        ),
        default=None,
    )
    evidence = (primary.id if primary else files["file"], files["article"])
    yield (
        f"Department assignment for this week — {scope} {briefs[weekday]} "
        "Respond with a proposal only. Identify unavailable evidence or services.",
        evidence,
        focus,
        "individual",
    )
    # Additional work is drawn from a distinct assignment or a concrete original
    # subject. Routine check-ins alone do not create additional obligations.
    if len(order) > 1:
        other = order[1 + (weekday % (len(order) - 1))]
        yield (
            f"Review the local records for this separate weekly objective — {goals[other]} "
            "Describe which facts are still needed and who should confirm them.",
            (files["report"], files["file"]),
            other,
            "individual",
        )
    elif topic and business_terms(topic) & business_terms(scope):
        yield (
            f"Assess the available evidence for {topic}. Check whether the figures in "
            "the department summary are relevant. Identify any missing detail in your response.",
            (files["table"], files["article"]),
            focus,
            "analysis",
        )


def _project_work(company, user, week, day, pid):
    brief = company.portfolio["projects"][pid]
    assignment = company.portfolio["employees"][user]["assignments"][pid]
    files = _materials(company, pid)
    role = assignment["role"]
    # Different teams need the same facts at different times. Phase and
    # employee determine the order of the five reviews within a week.
    offset = number(company.seed, pid, user, stage(brief, week)) % 5
    activity_day = DAYS[(DAYS.index(day) + offset) % 5]
    question, kinds = {
        "Monday": (
            "Identify the open scope question and the appropriate contact.",
            ("file", "article"),
        ),
        "Tuesday": (
            "Compare the reporting periods and explain a limit on the comparison.",
            ("table", "file"),
        ),
        "Wednesday": (
            "Review the criteria and identify an outstanding evidence requirement.",
            ("article", "report"),
        ),
        "Thursday": (
            "Check whether the working notes agree with the available figures.",
            ("report", "table"),
        ),
        "Friday": (
            "Assess the draft against the review criteria and list unresolved issues.",
            ("report", "article"),
        ),
    }[activity_day]
    if role == "coordinator":
        question += " Identify the next owner if another team is needed."
    elif role == "reviewer":
        question += " Separate your assessment from the author's account."
    return (
        f"{brief['title']} — planned focus: {stage(brief, week)}. "
        f"Your responsibility: {assignment['responsibility']} {question}",
        tuple(files[k] for k in kinds),
        None,
        "project_review" if role == "reviewer" else "project_work",
    )


def _exchanges(company, days):
    """Reserve a project update and an independent review on the next workday."""
    busy = set()
    for ordinal, later in zip(sorted(days), sorted(days)[1:]):
        for pid, project in company.portfolio["projects"].items():
            example = next(iter(days[ordinal].values()))[0]
            weekday = DAYS.index(example.day)
            # Each project has a weekly checkpoint, a midweek contribution
            # and additional review capacity during drafting and review.
            checkpoint = number(company.seed, pid, project["title"], "review") % 2
            window = stage(project, example.week)
            revision = weekday == 1 + checkpoint
            if not (
                revision
                or weekday == 4
                or (window in project["stages"][2:4] and weekday == 3)
            ):
                continue
            team = project["members"]
            start = (number(company.seed, pid) + ordinal) % len(team)
            for sender in team[start:] + team[:start]:
                if sender not in days[ordinal] or (ordinal, sender) in busy:
                    continue
                peer_list = company.portfolio["employees"][sender]["assignments"][pid][
                    "collaborators"
                ]
                peers = [
                    u
                    for u in peer_list
                    if u in days[later]
                    and (later, u) not in busy
                    and u in team
                    and company.people[u]["department"]
                    != company.people[sender]["department"]
                ]
                if peers:
                    reviewer = min(
                        peers,
                        key=lambda u: (
                            company.portfolio["employees"][u]["assignments"][pid][
                                "role"
                            ]
                            != "reviewer",
                            number(company.seed, pid, ordinal, u),
                        ),
                    )
                    busy.update(((ordinal, sender), (later, reviewer)))
                    yield (ordinal, sender), (later, reviewer), pid, revision
                    break


def replan(company, slots):
    """Build the same Agenda inputs as a native draft, with explicit paired work."""
    days = defaultdict(dict)
    for s in slots:
        days[s.ordinal].setdefault(s.user, []).append(s)
    jobs, pairs, metadata = {}, [], {}
    for ordinal, staff in days.items():
        for user, day in staff.items():
            s = day[0]
            profile = company.portfolio["employees"][user]
            projects = profile["projects"]
            # Rotate the employee's own work across projects. At the weekly
            # checkpoint, employees with two responsibilities review both.
            i = (number(company.seed, user) + ordinal) % len(projects)
            blocks = list(_department_work(company, day))
            blocks.append(_project_work(company, user, s.week, s.day, projects[i]))
            if len(projects) > 1 and s.day in ("Monday", "Friday"):
                blocks.append(
                    _project_work(company, user, s.week, s.day, projects[i - 1])
                )
            jobs[ordinal, user] = blocks
    exchanges = []
    for left, right, pid, revision in _exchanges(company, days):
        source = days[left[0]][left[1]][0]
        project = company.portfolio["projects"][pid]
        files = _materials(company, pid)
        title = company.assets[files["report"]].title
        focus = stage(project, source.week)
        purpose = f"{project['deliverable']} — {focus}"
        if revision:
            write = (
                f"Revise the project summary in “{title}” for {purpose}. "
                "Append a short observation or open issue grounded in the figures. Preserve earlier contributions."
            )
        else:
            write = f"Assess “{title}” for {purpose}. Identify one point the reporting figures support or leave unresolved."
        review = f"Review “{title}” independently for {purpose}. Check the scope against the project guidance."
        jobs[left].append(
            (
                write,
                (files["report"], files["table"]),
                None,
                "contribution" if revision else "assessment",
            )
        )
        jobs[right].append(
            (review, (files["report"], files["article"]), None, "peer_review")
        )
        exchanges.append(
            (left, right, "shared_record" if revision else "shared_evidence")
        )
    planned, proposals, last = [], {}, {}
    for key, blocks in jobs.items():
        ordinal, user = key
        original = days[ordinal][user][0]
        if not 2 <= len(blocks) <= 6:
            raise ValueError("Matrix workday outside the planned activity range")
        clocks = diversify_day_times(
            [{} for _ in blocks],
            f"{company.seed}:{user}:{original.week}:{original.day}",
            company.industry,
        )
        for index, ((text, ids, goal, kind), row) in enumerate(
            zip(blocks, clocks, strict=True)
        ):
            s = replace(original, index=index, activity=text, time=row["Time"])
            planned.append(s)
            proposals[s.key] = (ids, None)
            metadata[s.key] = (kind, goal)
            last[key] = s
    for left, right, basis in exchanges:
        pairs.append((last[left], last[right], basis))
    planned.sort(key=lambda s: (s.ordinal, s.time, s.user, s.index))
    return planned, proposals, metadata, pairs
