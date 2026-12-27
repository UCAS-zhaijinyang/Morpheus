"""One source of project membership and business inputs for planning and execution."""

import json
from pathlib import Path

from morpheus.enterprise.services import Company, INDUSTRIES, number
from .entities import supporting_record
from . import matrix
from .hierarchy import build_hierarchy, load_role_department_map


VERSION = "coordinated-v1"
CATALOG = json.loads(
    (
        Path(__file__).resolve().parents[3] / "config/department_workstreams.json"
    ).read_text()
)
CAPABILITIES = (
    "Employees can analyse existing documents and tables, prepare written work, "
    "exchange material asynchronously, maintain project documents, knowledge, "
    "task ownership, status and settings within their permissions. They can propose "
    "a meeting or a change. Attendance, calendar booking, live calls, external "
    "applications, software execution, training and deployment are unavailable. "
    "Plan achievable business outcomes, without prescribing tools or assuming results."
)


def setup_materials(company):
    """Supply synthetic starting evidence, distinct from any future work or decisions."""
    for project, team in company.members.items():
        dept = company.people[team[0]]["department"]
        topic, metric, groups, rule = CATALOG[company.industry].get(
            dept,
            (
                dept,
                "open reviews",
                ["intake", "review", "follow-up"],
                "Distinguish outstanding work from verified results.",
            ),
        )
        samples = ["area,previous_period,current_period"]
        for group in groups:
            values = [
                number(company.seed, company.industry, project, group, i) % 45 + 3
                for i in range(2)
            ]
            samples.append(f"{group},{values[0]},{values[1]}")
        entries = [
            ("table", f"{topic} — {metric}", "\n".join(samples)),
            ("article", f"{topic} — review guidance", rule),
            (
                "file",
                f"{topic} — scope and ownership",
                f"{dept} / {project}. Review owner: {team[0]}. "
                f"Coverage: {', '.join(groups)}. Compare {metric} across the two reporting periods. "
                "This departmental summary contains no individual records or sign-offs.",
            ),
            (
                "report",
                f"{topic} — working notes",
                f"{dept} / {project}. Working draft covering {', '.join(groups)}. "
                f"Open question: how should the team interpret {metric} across periods?",
            ),
        ]
        for kind, title, content in entries:
            company.add_project_resource(
                project,
                dict(
                    kind=kind,
                    title=title,
                    content=content,
                    protected=kind != "report",
                    classification="internal",
                ),
            )


def company_for_planning(
    profiles,
    hierarchy,
    industry,
    seed=17,
    *,
    cross_functional=False,
    matrix_version=matrix.VERSION,
):
    by_id = {
        m["id"]: (d["department"], d["leader_id"])
        for d in hierarchy["departments"]
        for m in d["members"]
    }
    people = [
        dict(p, department=by_id[p["id"]][0], head=by_id[p["id"]][1]) for p in profiles
    ]
    company = Company(industry, people, seed)
    setup_materials(company)
    if cross_functional:
        matrix.install(company, matrix_version)
    return company


def planning_context(profiles, hierarchy=None):
    """Only enterprise organizations have a published scenario and a project roster."""
    from morpheus.cli import context as config

    manifest = Path(config.profile_output_dir).parent / "scenario_manifest.json"
    if not manifest.is_file():
        return None
    meta = json.loads(manifest.read_text())
    if meta.get("scenario") not in INDUSTRIES:
        return None
    if hierarchy is None:
        hierarchy = build_hierarchy(
            profiles, load_role_department_map(config.company_config_path)
        )
    return company_for_planning(
        profiles,
        hierarchy,
        meta["scenario"],
        meta.get("seed", 17),
        cross_functional=meta.get("schedule_version") in matrix.VERSIONS,
        matrix_version=meta.get("schedule_version", matrix.VERSION),
    )


def employee_inputs(company, user):
    """Restrict a planner to the employee's own project and legitimate work material."""
    p = company.people[user]
    items = []
    for uid in (
        uid for pid in company.projects_for(user) for uid in company.projects[pid]
    ):
        asset = company.assets[uid]
        if not company.access(user, asset).view:
            continue
        meta = company.describe(user, asset)
        items.append(
            {
                k: meta[k]
                for k in (
                    "id",
                    "kind",
                    "title",
                    "may_edit_file",
                    "stage",
                    "classification",
                    "owner",
                    "protected",
                )
                if k in meta
            }
        )
        if company.portfolio:
            items[-1]["project"] = asset.project
    duties = []
    for item in items:
        record = supporting_record(company, item["id"])
        if record and user in record.get("maintainers", [record["maintainer"]]):
            duties.append(dict(resource=item["id"], responsibility=record["purpose"]))
    extra = {}
    if company.portfolio:
        profile = company.portfolio["employees"][user]
        extra["project_profile"] = profile
        extra["shared_projects"] = {
            pid: {
                k: company.portfolio["projects"][pid][k]
                for k in ("title", "goal", "deliverable", "stages", "members")
            }
            for pid in profile["projects"]
        }
    return dict(
        **extra,
        project=p["project"],
        members=company.team(user),
        materials=items,
        project_record_duties=duties,
    )


def department_inputs(company, department=None):
    projects = []
    for pid, team in company.members.items():
        if company.portfolio and pid in company.portfolio["projects"]:
            spec = company.portfolio["projects"][pid]
            if department and department not in spec["departments"]:
                continue
            row = {
                k: spec[k]
                for k in ("title", "goal", "deliverable", "stages", "responsibilities")
            }
            row.update(project=pid, lead=team[0])
            if department:
                row["assignments"] = {
                    u: company.portfolio["employees"][u]["assignments"][pid]
                    for u in team
                    if company.people[u]["department"] == department
                }
            projects.append(row)
            continue
        name = company.people[team[0]]["department"]
        if department is None or name == department:
            row = dict(
                project=pid,
                department=name,
                lead=team[0],
                size=len(team),
                materials=[
                    company.assets[k].title for k in company.department_resources[pid]
                ],
            )
            if department:
                row["members"] = team
            projects.append(row)
    return (
        CAPABILITIES
        + (
            " Coordinate the shared deliverables across departments. Each project stage "
            "is a two-week planning window. Assign the producers, the independent reviewers "
            "and a contingency for missing evidence. Do not presume completion."
            if company.portfolio
            else ""
        )
        + "\nProject capacity and initial sources\n"
        + json.dumps(projects, ensure_ascii=False)
    )
