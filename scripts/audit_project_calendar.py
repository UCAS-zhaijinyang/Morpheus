"""Audit planned project overlap from a single frozen matrix-v2 calendar.

Each activity counts in its primary workspace. Secondary materials, employee
memberships and planned exchanges are not observations of actual interactions.
The output is a planning report and must stay separate from public trajectories.
"""

# ruff: noqa: E402
import argparse
from collections import Counter, defaultdict
from hashlib import sha256
from itertools import combinations
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from morpheus.domain.calendar import DAYS
from morpheus.enterprise.identity import CORE_SURFACES
from morpheus.enterprise.project_trials import DEFAULT_GROUPS


def _roster(portfolio):
    people, projects = portfolio["employees"], portfolio["projects"]
    if not people or not projects:
        raise ValueError("Empty project portfolio")
    members = {}
    for pid, brief in projects.items():
        team = set(brief["members"])
        if not team or len(team) != len(brief["members"]) or not team <= people.keys():
            raise ValueError(f"Invalid project membership for {pid}")
        members[pid] = team
    for user, profile in people.items():
        enrolled = {pid for pid, team in members.items() if user in team}
        if (
            not enrolled
            or enrolled != set(profile["projects"])
            or len(enrolled) != len(profile["projects"])
        ):
            raise ValueError("Inconsistent employee and project rosters")
    return members


def _counts(days):
    return dict(employees=len({key[0] for key in days}), employee_days=len(days))


def audit(plan, mapping=None):
    """Check the frozen files and count distinct scheduled employees and days."""
    plan = Path(plan)
    meta = json.loads((plan / "manifest.json").read_text())
    if (
        meta.get("status") != "planned"
        or meta.get("schedule_mode") != "matrix"
        or meta.get("schedule_version") != "matrix-v2"
    ):
        raise ValueError("Expected a frozen matrix-v2 plan")
    raw = (plan / "portfolio.json").read_bytes()
    if sha256(raw).hexdigest() != meta.get("portfolio_digest"):
        raise ValueError("Project portfolio digest mismatch")
    portfolio = json.loads(raw)
    members = _roster(portfolio)
    if mapping is None:
        mapping = {p: DEFAULT_GROUPS.get(p) for p in members}
    if (
        not isinstance(mapping, dict)
        or mapping.keys() != members.keys()
        or any(g not in ("control", *CORE_SURFACES) for g in mapping.values())
    ):
        raise ValueError("Map each shared project to one recognized group")
    active = set(meta.get("active_users", portfolio["employees"]))
    if (
        not active
        or not active <= portfolio["employees"].keys()
        or len(active) != meta["employees"]
        or len(portfolio["employees"]) != meta["roster_size"]
    ):
        raise ValueError("Invalid active employee roster")

    projects = sorted(members)
    per_project = {pid: set() for pid in projects}
    per_day = defaultdict(set)
    slots = defaultdict(set)
    counts = Counter()
    department_days = set()
    digest = sha256()
    previous = None
    with (plan / "agenda.jsonl").open("rb") as stream:
        for line in stream:
            digest.update(line)
            row = json.loads(line)
            user, week, day = row["user"], row["week"], row["day"]
            time, index, pid = row["time"], row["index"], row["project"]
            key = user, week, day
            if (
                user not in active
                or type(week) is not int
                or week < 1
                or day not in DAYS[:5]
                or type(index) is not int
                or index < 0
                or index in slots[key]
                or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", time)
            ):
                raise ValueError("Invalid or duplicate calendar activity")
            moment = (week, DAYS.index(day), time, user)
            if previous and moment <= previous:
                raise ValueError("Unordered calendar or conflicting activity times")
            previous = moment
            slots[key].add(index)
            if pid in members:
                if user not in members[pid]:
                    raise ValueError(f"Activity outside project membership for {pid}")
                per_project[pid].add(key)
                per_day[key].add(pid)
                counts[pid] += 1
            elif re.fullmatch(r"P[0-9]{3,}", pid):
                department_days.add(key)
                counts["department"] += 1
            else:
                raise ValueError(f"Unknown workspace {pid}")
    if digest.hexdigest() != meta.get("calendar_digest"):
        raise ValueError("Calendar digest mismatch")
    dates = {k[1:] for k in slots}
    if (
        len(slots) != meta["person_days"]
        or counts.total() != meta["activities"]
        or len(slots) != len(active) * len(dates)
        or not dates
        or any(
            not 2 <= len(indices) <= 6 or indices != set(range(len(indices)))
            for indices in slots.values()
        )
    ):
        raise ValueError("Incomplete employee-day coverage or activity counts")

    def totals(pids):
        days = set().union(*(per_project[p] for p in pids))
        return dict(
            roster_employees=len(set().union(*(members[p] for p in pids))),
            activities=sum(counts[p] for p in pids),
            **_counts(days),
        )

    by_day = [{mapping[pid] for pid in pids} for pids in per_day.values()]
    summary = dict(
        **_counts(slots),
        activities=counts.total(),
        shared_project_activities=counts.total() - counts["department"],
        department_activities=counts["department"],
        department_only_days=len(slots) - len(per_day),
        shared_project_days=len(per_day),
        department_and_project_days=len(department_days & per_day.keys()),
        multi_project_days=sum(len(pids) > 1 for pids in per_day.values()),
        control_only_project_days=sum(groups == {"control"} for groups in by_day),
        mixed_control_experiment_days=sum(
            "control" in groups and len(groups) > 1 for groups in by_day
        ),
        multi_experiment_group_days=sum(
            len(groups - {"control"}) > 1 for groups in by_day
        ),
        # The union avoids double counting a day with two groups and a control.
        overlap_days=sum(len(groups) > 1 for groups in by_day),
    )
    return dict(
        mode="planned_project_overlap",
        industry=meta["industry"],
        calendar_digest=meta["calendar_digest"],
        portfolio_digest=meta["portfolio_digest"],
        mapping=dict(mapping),
        summary=summary,
        projects={p: dict(group=mapping[p], **totals([p])) for p in projects},
        groups={
            group: totals([p for p in projects if mapping[p] == group])
            for group in ("control", *CORE_SURFACES)
        },
        project_pairs=[
            dict(
                left=a,
                right=b,
                roster_employees=len(members[a] & members[b]),
                **_counts(per_project[a] & per_project[b]),
            )
            for a, b in combinations(projects, 2)
        ],
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path, help="one company plan directory")
    parser.add_argument("--mapping", type=Path, help="JSON object of project to group")
    args = parser.parse_args()
    mapping = json.loads(args.mapping.read_text()) if args.mapping else None
    print(json.dumps(audit(args.plan, mapping), indent=2))


if __name__ == "__main__":
    main()
