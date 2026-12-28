"""Personal observations, episodic recall and the two employee decisions."""

import json
from .snapshot import employee_view
from .storage import encode, require, state
from .retrieval import terms


def install(db):
    """Each commitment comes from the employee's review of a real delegation."""
    db.execute("""CREATE TABLE IF NOT EXISTS employee_commitment(
        source TEXT PRIMARY KEY REFERENCES harness_delegation(delegation_id),
        uid TEXT NOT NULL REFERENCES employee, team TEXT NOT NULL REFERENCES project,
        day INTEGER NOT NULL, minute INTEGER NOT NULL, follow_up TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('open','closed')),
        closed_by TEXT REFERENCES harness_delegation(delegation_id),
        closed_day INTEGER, closed_minute INTEGER)""")


def commitments(db, uid):
    """Open intentions survive the episodic recall window. They are not work assignments."""
    return [
        dict(source=source, project=team, day=day, minute=minute, follow_up=note)
        for source, team, day, minute, note in db.execute(
            """SELECT source,team,day,minute,follow_up
               FROM employee_commitment JOIN group_member USING(uid,team)
               WHERE uid=? AND status='open' ORDER BY day,minute,source""",
            (uid,),
        )
    ]


def apply_review(db, uid, team, delegation_id, review):
    """Close only explicitly named prior commitments belonging to this employee and project."""
    now = state(db)
    note = review["follow_up"].strip()
    with db:
        require(
            db.execute(
                """SELECT 1 FROM harness_delegation d JOIN group_member g
                   ON g.uid=d.employee AND g.team=d.work_id
                   WHERE d.delegation_id=? AND d.employee=? AND d.work_id=?""",
                (delegation_id, uid, team),
            ).fetchone(),
            "invalid review source",
        )
        for source in review.get("close", []):
            updated = db.execute(
                """UPDATE employee_commitment SET status='closed',closed_by=?,closed_day=?,closed_minute=?
                   WHERE source=? AND uid=? AND team=? AND status='open'""",
                (delegation_id, now["day"], now["minute"], source, uid, team),
            )
            require(updated.rowcount == 1, "unknown open commitment")
        if note:
            db.execute(
                """INSERT INTO employee_commitment(source,uid,team,day,minute,follow_up,status)
                   VALUES(?,?,?,?,?,?,'open')""",
                (delegation_id, uid, team, now["day"], now["minute"], note),
            )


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
        commitments=commitments(db, uid),
    )


def _decision(raw, keys, *, closable=None):
    data = json.loads(raw)
    require(isinstance(data, dict), "unexpected decision schema")
    close = data.pop("close", []) if closable is not None else []
    require(set(data) == set(keys), "unexpected decision schema")
    require(
        isinstance(close, list)
        and all(isinstance(source, str) and source in closable for source in close)
        and len(set(close)) == len(close),
        "unknown open commitment",
    )
    require(
        all(isinstance(v, str) and len(v) <= 2048 for v in data.values()), "invalid employee text"
    )
    result = {k: v.strip() for k, v in data.items()}
    if close:
        result["close"] = close
    return result


def decide(view, choose):
    raw = choose(
        "你是以下岗位的员工。结合职责、当前信息和同事动态，决定此刻要推进的工作，也可以等待。"
        "commitments 是你本人曾记录的未决意向，是否跟进由你判断。资料目录和未读通知不代表已读正文。"
        "所有业务由共享助手按你的权限办理，包括查询资料、与同事协作，或在有权参与的事项中登记客户影响判断。"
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


def review_input(view, plan, job):
    """Return exactly the receipt prefixes, answer and personal context shown for review."""
    receipts = []
    for record in job["records"]:
        result = encode(record["result"])
        excerpt = result[:1200]
        receipts.append(
            dict(
                operation=record["tool"],
                ok=record["ok"],
                result=excerpt,
                visible_chars=len(excerpt),
                total_chars=len(result),
            )
        )
    return dict(
        role=view["employee"]["role"],
        goal=view["employee"]["projects"][plan["project"]]["goal"],
        request=plan["request"],
        answer=job["answer"],
        receipts=receipts,
        error=job.get("error"),
        commitments=[c for c in view.get("commitments", []) if c["project"] == plan["project"]],
    )


def evaluate(view, plan, job, choose):
    visible = review_input(view, plan, job)
    raw = choose(
        "你是原委托员工。根据答复与可见回执判断是否采纳。截取的回执以可见内容为准，采纳不代表业务完成。"
        "返回 JSON，decision（accept、revise、wait 或 reject）、summary（本人看到的结果）、"
        "follow_up（本人新增的跟进意向，无则为空）为字符串。"
        "可选字段 close 为明确结束的已有意向的 source 字符串数组。未指定的意向保持开放。\n"
        + encode(visible)
    )
    review = _decision(
        raw,
        ("decision", "summary", "follow_up"),
        closable={c["source"] for c in visible["commitments"]},
    )
    require(
        review["decision"] in {"accept", "revise", "wait", "reject"} and review["summary"],
        "invalid evaluation",
    )
    return review
