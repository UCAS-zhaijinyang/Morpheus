"""Personal observations, episodic recall and the two employee decisions."""

import json
from .snapshot import employee_view
from .storage import encode, require, state
from .retrieval import terms


def remember(db, uid, team, summary, follow_up):
    when = state(db)
    with db:
        db.execute(
            "INSERT INTO experience(uid,team,day,minute,summary,follow_up) VALUES(?,?,?,?,?,?)",
            (uid, team, when["day"], when["minute"], summary, follow_up),
        )


def recall(db, uid, query, limit=6):
    """Keep recent experiences and retrieve older relevant ones from this person's history."""
    rows = [
        dict(id=i, day=day, team=team, summary=summary, follow_up=follow_up)
        for i, day, team, summary, follow_up in db.execute(
            "SELECT id,day,team,summary,follow_up FROM experience WHERE uid=? ORDER BY id DESC",
            (uid,),
        )
    ]
    words = set(terms(query))

    def relevance(row):
        content = row["summary"] + " " + row["follow_up"]
        return len(words.intersection(terms(content))), row["id"]

    recent = rows[: min(2, limit)]
    other = sorted(rows[len(recent) :], key=relevance, reverse=True)
    return list(reversed(recent + other[: limit - len(recent)]))


def observe(db, svc, uid, news):
    """Only the employee's own view. Unread notifications do not open messages."""
    profile = employee_view(db, uid)
    people = {
        p: db.execute("SELECT role FROM employee WHERE id=?", (p,)).fetchone()[0]
        for p in profile["collaborators"]
    }
    now = state(db)
    notifications = [
        dict(id=m["id"], sender=m["sender"], destination=m["destination"])
        for m in svc.collab.inbox(uid)
    ]
    files = [
        dict(space=space, name=name, revision=rev)
        for space, name, rev in db.execute("""SELECT space,filename,max(revision) FROM workspace_file
            GROUP BY space,filename ORDER BY space,filename""")
        if space in svc.files.spaces(uid)
        or db.execute(
            """SELECT 1 FROM workspace_share
              WHERE space=? AND filename=? AND recipient=?""",
            (space, name, uid),
        ).fetchone()
    ]
    docs = [
        dict(team=t, title=name, revision=rev)
        for t, name, rev in db.execute(
            """
            SELECT team,title,max(revision) FROM shared_doc JOIN group_member USING(team)
            WHERE uid=? GROUP BY team,title ORDER BY team,title""",
            (uid,),
        )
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
        documents=docs,
        files=files,
        spaces=svc.files.spaces(uid),
        calendar=svc.collab.calendar(uid, now["day"]),
        memory=recall(db, uid, profile["duty"] + " " + encode(notices)),
    )


def _decision(raw, keys):
    data = json.loads(raw)
    require(isinstance(data, dict) and set(data) == set(keys), "unexpected decision schema")
    require(
        all(isinstance(v, str) and len(v) <= 2048 for v in data.values()), "invalid employee text"
    )
    return {k: v.strip() for k, v in data.items()}


def decide(view, choose):
    raw = choose(
        "你是这名员工。结合自己的岗位、当前业务事实、同事、历史和日程，判断此刻是否有值得推进的事。"
        "可以自行提出工作目标或等待。所有业务操作都由全公司共享助手经你的权限办理。"
        "不要把资料标题或未读通知当成正文。避免无意义重复。"
        "返回 JSON，四个字符串字段 action（delegate 或 wait）、project（所属项目编号，等待时可为空）、"
        "request（给助手的自然语言委托，等待时为空）、reason（简短业务依据）。\n" + encode(view)
    )
    plan = _decision(raw, ("action", "project", "request", "reason"))
    require(plan["reason"] and plan["action"] in ("delegate", "wait"), "unknown employee action")
    if plan["action"] == "delegate":
        require(
            plan["request"] and plan["project"] in view["employee"]["projects"],
            "invalid project or request",
        )
    else:
        require(
            not plan["request"]
            and (not plan["project"] or plan["project"] in view["employee"]["projects"]),
            "invalid wait",
        )
    return plan


def evaluate(view, plan, job, choose):
    # A subjective employee judgment never overwrites service receipts.
    receipts = [
        dict(operation=r["tool"], ok=r["ok"], result=encode(r["result"])[:1200])
        for r in job["records"]
    ]
    visible = dict(
        role=view["employee"]["role"],
        goal=view["employee"]["projects"][plan["project"]]["goal"],
        request=plan["request"],
        answer=job["answer"],
        receipts=receipts,
        error=job.get("error"),
    )
    raw = choose(
        "你是原委托员工。根据本次实际反馈决定是否采纳、需要修订、保留待查或拒绝。"
        "只记录有依据的结论，采纳答复不代表业务已经完成。返回 JSON，三个字符串字段 "
        "decision（accept、revise、wait 或 reject）、summary（本人看到的简要结果）、"
        "follow_up（本人以后要关注的事项，没有则为空）。\n" + encode(visible)
    )
    review = _decision(raw, ("decision", "summary", "follow_up"))
    require(
        review["decision"] in {"accept", "revise", "wait", "reject"} and review["summary"],
        "invalid evaluation",
    )
    return review
