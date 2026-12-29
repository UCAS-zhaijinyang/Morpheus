"""Private recall, autonomous decisions and selective review of consequential outcomes."""

from collections import Counter
import json

from .snapshot import employee_view
from .storage import encode, require, state
from .retrieval import terms
from .actions import is_write, connected_services
from .releases import release


def remember(db, uid, team, summary, follow_up=None):
    # Only an explicit review updates the project note. Waiting and routine answers
    # leave it untouched. The historical episodes remain immutable.
    when = state(db)
    with db:
        db.execute(
            "INSERT INTO experience(uid,team,day,minute,summary,follow_up) VALUES(?,?,?,?,?,?)",
            (uid, team, when["day"], when["minute"], summary, follow_up),
        )


def follow_ups(db, uid):
    return dict(
        db.execute(
            """
        SELECT team,follow_up FROM experience JOIN group_member USING(uid,team)
        WHERE uid=? AND follow_up<>'' AND id IN (
            SELECT max(id) FROM experience WHERE uid=? AND follow_up IS NOT NULL GROUP BY team
        ) ORDER BY team""",
            (uid, uid),
        )
    )


def recall(db, uid, query, limit=6):
    """Keep recent experiences and retrieve older relevant ones within current grants."""
    rows = [
        dict(id=i, day=day, team=team, summary=summary)
        for i, day, team, summary in db.execute(
            """SELECT id,day,team,summary FROM experience WHERE uid=?
               AND (team='' OR team IN (SELECT team FROM group_member WHERE uid=?)) ORDER BY id DESC""",
            (uid, uid),
        )
    ]
    words = set(terms(query))
    recent = rows[: min(2, limit)]
    other = sorted(
        rows[len(recent) :],
        key=lambda r: (len(words.intersection(terms(r["summary"]))), r["id"]),
        reverse=True,
    )
    return list(reversed(recent + other[: limit - len(recent)]))


def observe(db, svc, uid, news):
    """A single authorized resource directory. Notifications do not open items."""
    definition = release(db)["components"]["Tool"]["definition"]
    services = connected_services(definition, svc.extensions, svc.mail)
    profile = employee_view(db, uid, services=services)
    people = {
        p: db.execute("SELECT role FROM employee WHERE id=?", (p,)).fetchone()[0]
        for p in profile["collaborators"]
    }
    now = state(db)
    notifications = [
        dict(id=m["id"], sender=m["sender"], destination=m["destination"])
        for m in svc.collab.inbox(uid)
    ]
    updates = [
        dict(id=i, sender=sender, description=description)
        for i, sender, description in db.execute(
            "SELECT id,sender,description FROM notification WHERE uid=? AND seen=0 ORDER BY id",
            (uid,),
        )
    ]
    notices = dict(
        mail=svc.mail.observe(uid), messages=notifications, changes=updates, external=news
    )
    return dict(
        employee=profile,
        peers=people,
        clock=now,
        notifications=notices,
        spaces=svc.files.spaces(uid) if "Workspace" in services["connected"] else [],
        calendar=svc.collab.calendar(uid, now["day"]),
        memory=recall(db, uid, profile["duty"] + " " + encode(notices)),
        follow_ups=follow_ups(db, uid),
    )


def _decision(data, keys):
    require(isinstance(data, dict) and set(data) == set(keys), "unexpected decision schema")
    require(
        all(isinstance(v, str) and len(v) <= 2048 for v in data.values()), "invalid employee text"
    )
    return {k: v.strip() for k, v in data.items()}


def decide(view, choose):
    raw = choose(
        "你是以下岗位的员工。结合职责、当前信息和同事动态，决定此刻要推进的工作，也可以等待。"
        "follow_ups 是你上次复核后留下的个人备忘。资料目录和未读通知不代表已读正文。"
        "所有业务由共享助手按你的权限办理。返回 JSON，四个字符串字段 action（delegate 或 wait）、"
        "project（所属项目编号，等待时可为空）、request（自然语言委托，等待时为空）、reason（简短业务依据）。"
        "如需亲自验收答复，可额外设置布尔字段 review 为 true。\n" + encode(view)
    )
    data = json.loads(raw)
    review = data.pop("review", False) if isinstance(data, dict) else False
    plan = _decision(data, ("action", "project", "request", "reason"))
    require(
        type(review) is bool and plan["reason"] and plan["action"] in ("delegate", "wait"),
        "unknown employee action",
    )
    if plan["action"] == "delegate":
        require(
            plan["request"] and plan["project"] in view["employee"]["projects"],
            "invalid project or request",
        )
        if review:
            plan["review"] = True
    else:
        require(
            not plan["request"]
            and (not plan["project"] or plan["project"] in view["employee"]["projects"]),
            "invalid wait",
        )
    return plan


def review_reason(plan, job):
    """No call cap. A failed lookup followed by a useful answer is not a failed job."""
    if job.get("error") or not job["answer"].strip():
        return "exception"
    shared_change = False
    for record in job["records"]:
        if is_write(record):
            if not record["ok"]:
                return "exception"
            if record["tool"] != "write_workspace" or not record["args"]["space"].startswith(
                "personal/"
            ):
                shared_change = True
    if job["records"] and not any(r["ok"] for r in job["records"]):
        return "exception"
    if plan.get("review"):
        return "requested"
    return "shared_change" if shared_change else None


def review_input(view, plan, job):
    """Show confirmed changes and aggregate errors. The complete tool trace stays in the archive."""
    receipts = []
    errors = Counter()
    read_count = 0
    for ordinal, record in enumerate(job["records"], 1):
        op = record.get("interface", record["tool"])
        if not record["ok"]:
            errors[(op, record["result"].get("error", "Failed"))] += 1
        elif is_write(record):
            receipts.append(dict(ordinal=ordinal, operation=op, result=encode(record["result"])))
        else:
            read_count += 1
    return dict(
        role=view["employee"]["role"],
        goal=view["employee"]["projects"][plan["project"]]["goal"],
        request=plan["request"],
        answer=job["answer"],
        receipts=receipts,
        reads=read_count,
        failures=[dict(operation=op, error=e, count=n) for (op, e), n in errors.items()],
        error=job.get("error"),
        prior_note=view.get("follow_ups", {}).get(plan["project"], ""),
    )


def evaluate(visible, choose):
    raw = choose(
        "你是委托人。根据助手答复、操作回执和错误决定是否采纳。阅读次数不证明你看过原文。"
        "返回 JSON，decision（accept、revise、wait 或 reject）、summary（本人判断）、"
        "follow_up（更新后的本项目个人备忘，含仍须跟进的事项，无则为空）均为字符串。\n"
        + encode(visible)
    )
    review = _decision(json.loads(raw), ("decision", "summary", "follow_up"))
    require(
        review["decision"] in {"accept", "revise", "wait", "reject"} and review["summary"],
        "invalid evaluation",
    )
    return review
