"""Project meeting proposals survive independently of minutes and release decisions."""

from collections import Counter
import json

from morpheus.world.disclosure import project_text
from . import releases
from .snapshot import _meta
from .storage import encode, state


def install(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS harness_improvement(
          id INTEGER PRIMARY KEY, day INTEGER NOT NULL, team TEXT REFERENCES project(team),
          author TEXT REFERENCES employee, component TEXT REFERENCES component,
          problem TEXT NOT NULL, change TEXT NOT NULL, opinions TEXT NOT NULL,
          minutes_ref TEXT, opened_seq INTEGER NOT NULL, UNIQUE(day,team,author));
        CREATE TABLE IF NOT EXISTS improvement_review(
          id INTEGER REFERENCES harness_improvement, revision INTEGER NOT NULL,
          day INTEGER NOT NULL, delegation TEXT REFERENCES harness_delegation,
          reviewer TEXT REFERENCES employee, status TEXT NOT NULL, reason TEXT NOT NULL,
          release TEXT REFERENCES harness_release, PRIMARY KEY(id,revision));
        CREATE VIEW IF NOT EXISTS improvement_head AS
          SELECT i.*,coalesce(r.revision,1) AS revision,coalesce(r.status,'pending') AS status,
                 r.reviewer,r.reason,r.release FROM harness_improvement i
          LEFT JOIN improvement_review r ON r.id=i.id
             AND r.revision=(SELECT max(revision) FROM improvement_review WHERE id=i.id);
    """)


def _public_items(contributions):
    """Only the shared problem, proposed change and authorized peer responses leave the meeting."""
    for row in contributions:
        if "proposal" not in row:
            continue
        author, item = row["uid"], row["proposal"]
        opinions = [
            dict(reviewer=r["uid"], decision=vote["decision"], rationale=vote["rationale"])
            for r in contributions
            if (vote := r.get("opinion")) and vote["author"] == author
        ]
        yield dict(
            author=author,
            component=item["component"],
            problem=item["problem"],
            change=item["change"],
            opinions=opinions,
        )


def appendix(contributions):
    """Attach validated statements verbatim, separate from the chair's generated text."""
    lines = []
    labels = {"accept": "支持", "decline": "反对", "defer": "暂缓"}
    for item in _public_items(contributions):
        lines.append(
            f"- {item['author']} 建议改进 {item['component']}。{item['problem']} {item['change']}"
        )
        for vote in item["opinions"]:
            lines.append(
                f"  {vote['reviewer']} 表示{labels[vote['decision']]}。{vote['rationale']}"
            )
    return "\n\n附录　共享助手改进建议与发言意见（未经发布）\n" + "\n".join(lines) if lines else ""


def record(db, event):
    for item in _public_items(event["contributions"]):
        db.execute(
            """INSERT INTO harness_improvement
               (day,team,author,component,problem,change,opinions,minutes_ref,opened_seq)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                event["day"],
                event["team"],
                item["author"],
                item["component"],
                item["problem"],
                item["change"],
                encode(item["opinions"]),
                event["minutes_ref"],
                event["view_seq"],
            ),
        )


def pending(db, uid):
    """Show the latest evaluation or deferral, while preserving earlier decisions for replay."""
    groups = {}
    rows = db.execute(
        """SELECT i.id,i.day,i.team,i.author,i.component,i.problem,i.change,i.opinions,
                  i.minutes_ref,i.revision,i.status,i.reviewer,i.reason
           FROM improvement_head i JOIN group_member g ON i.team=g.team
           JOIN publisher p ON p.employee=g.uid AND p.name=i.component
           WHERE g.uid=? AND i.day<=? AND i.status IN ('pending','evaluate','defer')
           ORDER BY i.id""",
        (uid, state(db)["day"]),
    )
    keys = [column[0] for column in rows.description]
    for row in rows:
        item = dict(zip(keys, row))
        item["opinions"] = json.loads(item["opinions"])
        groups.setdefault(item["team"], []).append(item)
    return groups


_CONTROLS = {
    "Prompt": "共享助手的工作说明 template",
    "Skill": "规程名称 name 和检查项 checks",
    "Memory": (
        "共享经验 entries、项目经验 projects。可选 on_miss 省略时沿用现状，"
        "hint 区分无匹配并提示改查，keyword 允许一次同项目关键词回退，未命中再提示。"
        "不改变服务故障重试或算法代码"
    ),
    "RAG": "现有检索源 sources 的可用范围，不能新增数据源或修改检索器",
    "Tool": "已接入服务的目录与说明，不能增加凭证、权限或新的服务实现",
}


def editable(names):
    return {name: _CONTROLS[name] for name in names}


def controls(items):
    """Describe the editable surface only for components in this employee's authorized queue."""
    return editable(row["component"] for row in items)


def after_review(db, pending, day):
    """A voluntary choice in an existing work round, only after a held project review."""
    if not pending:
        return {}
    held = {
        t
        for (t,) in db.execute(
            "SELECT team FROM project_session WHERE day=? AND status='held'", (day,)
        )
    }
    return {
        team: dict(ids=[row["id"] for row in items], editable=controls(items))
        for team, items in pending.items()
        if team in held
    }


def _confirmed(db, uid, item, version):
    # The suggestion stays private to its source project. Its authorized reviewer
    # can cite their own product release without copying the source discussion.
    product = _meta(db, "normal_config").get("operations", {}).get("harness_project")
    return db.execute(
        """SELECT 1 FROM service_action a
           JOIN harness_release h ON h.version=a.version AND h.publisher=a.employee
           JOIN harness_revision r ON r.published_in=h.version
           JOIN harness_revision previous ON previous.name=r.name AND previous.revision=r.revision-1
           WHERE a.tool='publish_component' AND a.outcome='write' AND a.receipt IS NOT NULL
             AND a.employee=? AND (a.work_id=? OR (a.work_id=? AND EXISTS (
                 SELECT 1 FROM group_member WHERE team=a.work_id AND uid=a.employee)))
             AND r.name=? AND a.version=?
             AND a.seq>(SELECT opened_seq FROM harness_improvement WHERE id=?)
             AND a.object_key=? AND r.definition<>previous.definition""",
        (
            uid,
            item["team"],
            product,
            item["component"],
            version,
            item["id"],
            encode(["component", item["component"]]),
        ),
    ).fetchone()


class Review:
    name = "Maintenance"

    def __init__(self, db, team, delegation):
        self.db, self.team, self.delegation = db, team, delegation

    def tools(self, uid):
        db, team, delegation = self.db, self.team, self.delegation
        if team not in pending(db, uid):
            return []

        def review_improvement(
            id: str, base: str, decision: str, reason: str, release: str = "none"
        ):
            """Record the authorized employee's decision about a meeting suggestion. Use its id and current revision as base. evaluate or defer keeps it open. decline or development closes it with a reason. published links your exact confirmed release for this project and component. Omit release otherwise. Never publishes a component or creates a task."""
            with releases._atomic(db):
                item = next((r for r in pending(db, uid).get(team, []) if str(r["id"]) == id), None)
                if (
                    not item
                    or not db.execute(
                        """SELECT 1 FROM harness_delegation
                       WHERE delegation_id=? AND employee=? AND work_id=?""",
                        (delegation, uid, team),
                    ).fetchone()
                ):
                    return {"error": "No pending suggestion available in this project"}
                if str(item["revision"]) != base:
                    return {"error": "Stale suggestion revision"}
                if decision not in {"evaluate", "defer", "decline", "development", "published"}:
                    return {"error": "Unknown suggestion decision"}
                if not project_text(db, team, reason) or len(reason) > 1024:
                    return {"error": "Give a project-shareable reason up to 1024 characters"}
                if decision == "published":
                    if not _confirmed(db, uid, item, release):
                        return {"error": "No matching release receipt after the suggestion"}
                elif release != "none":
                    return {"error": "Only published decisions reference a release"}
                result = dict(
                    id=item["id"],
                    team=team,
                    component=item["component"],
                    revision=item["revision"] + 1,
                    status=decision,
                    reviewer=uid,
                    reason=reason.strip(),
                    release=release if decision == "published" else None,
                )
                db.execute(
                    """INSERT INTO improvement_review VALUES
                       (:id,:revision,:day,:delegation,:reviewer,:status,:reason,:release)""",
                    dict(result, day=state(db)["day"], delegation=delegation),
                )
                return result

        return [review_improvement]


def summary(db, after=0):
    decisions = list(
        db.execute(
            """SELECT r.id,i.component,r.reviewer,r.status,r.release FROM improvement_review r
           JOIN harness_improvement i USING(id) WHERE r.day>? ORDER BY r.day,r.id,r.revision""",
            (after,),
        )
    )
    return dict(
        proposed=db.execute(
            "SELECT count(*) FROM harness_improvement WHERE day>?", (after,)
        ).fetchone()[0],
        decisions=dict(Counter(row[3] for row in decisions)),
        pending_end=db.execute("""SELECT count(*) FROM improvement_head
            WHERE status IN ('pending','evaluate','defer')""").fetchone()[0],
        published=[
            dict(id=i, component=c, reviewer=u, release=v)
            for i, c, u, status, v in decisions
            if status == "published"
        ],
    )
