"""Build staffed project functions independently of customer volume or event timing."""

from collections import defaultdict
from copy import deepcopy
from random import Random


def build(c):
    """Keep the named roster and distribute new specialist positions across eligible teams."""
    enterprise, org = c["enterprise"], c["organization"]
    rng = Random(enterprise["seed"])
    people = org["people"]
    projects = org["projects"][: enterprise["projects"]]
    channels = {p["team"]: p.get("channel") for p in projects}
    merged = org["combined"] if enterprise["departments"] == 4 else {}
    reserved = set(people) | {p["team"] for p in projects}
    principals = {p["lead"] for p in projects} | set(c["harness"]["publishers"])
    styles = ("审慎细致", "注重时效", "善于协调", "重视数据")
    directory = {}
    positions = {}
    for uid, person in sorted(people.items()):
        teams = tuple(p["team"] for p in projects if uid in p["members"])
        if not teams or not person.get("function"):
            raise ValueError("each employee needs a function and project membership")
        department = merged.get(person["department"], person["department"])
        directory[uid] = dict(
            deepcopy(person),
            developer=person.get("developer", False),
            department=department,
            teams=teams,
            style=rng.choice(styles),
        )
        if uid not in principals:
            for team in teams:
                # These specialists own incident partitions. Mere membership of a
                # reporting project does not create another incident-handling role.
                if person["function"] in {"customer", "monitoring"} and channels[team] == "impact":
                    continue
                # Multiple incumbents in one function do not multiply its growth weight.
                positions.setdefault((team, person["function"]), uid)

    slots = sorted(positions)
    needed = enterprise["employees"] - len(directory)
    if needed < 0 or (needed and not slots):
        raise ValueError("invalid staffing level or no eligible specialist position")
    rng.shuffle(slots)
    serial = 0
    for i in range(needed):
        serial += 1
        while f"staff-{serial:02}" in reserved:
            serial += 1
        team, function = slots[i % len(slots)]
        person = directory[positions[team, function]]
        focus = person["skills"][(i // len(slots)) % len(person["skills"])]
        directory[f"staff-{serial:02}"] = dict(
            role=person["role"],
            department=person["department"],
            developer=person["developer"],
            skills=list(person["skills"]),
            duty=f"{person['duty']}在 {team} 项目中侧重{focus}。",
            function=function,
            style=rng.choice(styles),
            teams=(team,),
        )

    # Partition responsibility within a function without granting access to other projects.
    groups = defaultdict(list)
    for uid, person in sorted(directory.items()):
        for team in person["teams"]:
            groups[team, person["function"]].append(uid)
    for uid, person in directory.items():
        scopes = []
        for team in person["teams"]:
            group = groups[team, person["function"]]
            area = "全区" if len(group) == 1 else f"第 {group.index(uid) + 1}/{len(group)} 区"
            scopes.append(f"{team} 项目本职能{area}")
        person["scope"] = "、".join(scopes)
    return directory
