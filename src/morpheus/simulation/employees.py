"""Private recall, autonomous decisions and selective review of consequential outcomes."""

from collections import Counter
import json

from .snapshot import _meta, employee_view
from .storage import encode, require, state
from .retrieval import terms
from .actions import is_write, connected_services
from .releases import release


def remember(db, uid, team, summary, follow_up=None, *, job=None):
    # Omission preserves the last project note. An explicit empty string clears it.
    when = state(db)
    facts = encode(operation_facts(job)) if job is not None else None
    with db:
        db.execute(
            "INSERT INTO experience(uid,team,day,minute,summary,follow_up,facts) VALUES(?,?,?,?,?,?,?)",
            (uid, team, when["day"], when["minute"], summary, follow_up, facts),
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
        dict(
            id=i,
            day=day,
            team=team,
            summary=summary,
            **({"facts": json.loads(facts)} if facts else {}),
        )
        for i, day, team, summary, facts in db.execute(
            """SELECT id,day,team,summary,facts FROM experience WHERE uid=?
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


def _project_progress(db, uid, view):
    """Keep the latest personal record per current project even outside the recall window."""
    progress = {team: dict(last_action="none") for team in view["employee"]["projects"]}
    recalled = {row["id"] for row in view["memory"]}
    for team, i, day, summary, facts in db.execute(
        """SELECT team,id,day,summary,facts FROM experience JOIN group_member USING(uid,team)
           WHERE uid=? AND id IN (SELECT max(id) FROM experience WHERE uid=? GROUP BY team)""",
        (uid, uid),
    ):
        action = "wait"
        if facts is not None:
            action = "assistant_error" if json.loads(facts)["error"] else "delegate"
        row = progress[team]
        row.update(day=day, last_action=action, memory_id=i)
        # Refer to full records already in the observation. Only preview older text.
        if i not in recalled:
            row["summary"] = summary[:120] + ("…" if len(summary) > 120 else "")
        if team in view["follow_ups"]:
            note = view["follow_ups"][team]
            row["next_step_or_wait_for"] = note[:120] + ("…" if len(note) > 120 else "")
    return progress


def inbox(db, svc, uid):
    """Only unread notification metadata. No service read or acknowledgement."""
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
    return dict(mail=svc.mail.observe(uid), messages=notifications, changes=updates)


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
    notices = dict(inbox(db, svc, uid), external=news)
    view = dict(
        employee=profile,
        peers=people,
        clock=now,
        notifications=notices,
        spaces=svc.files.spaces(uid) if "Workspace" in services["connected"] else [],
        calendar=svc.collab.calendar(uid, now["day"]),
        memory=recall(db, uid, profile["duty"] + " " + encode(notices)),
        follow_ups=follow_ups(db, uid),
    )
    if isinstance(_meta(db, "normal_config").get("growth"), dict):
        view["project_progress"] = _project_progress(db, uid, view)
    return view


def _decision(data, keys):
    require(isinstance(data, dict) and set(data) == set(keys), "unexpected decision schema")
    require(
        all(isinstance(v, str) and len(v) <= 2048 for v in data.values()), "invalid employee text"
    )
    return {k: v.strip() for k, v in data.items()}


def decision_format(kind, *, agenda=None):
    """Constrain the response envelope only. Project and work choices remain the employee's."""
    if kind == "employee":
        fields = {
            "action": dict(type="string", enum=["delegate", "wait"]),
            "project": dict(type="string"),
            "request": dict(type="string"),
            "reason": dict(type="string"),
            "review": dict(type="boolean"),
            "follow_up": dict(type=["string", "null"]),
        }
    elif kind == "meeting":
        fields = {"text": dict(type="string"), **(agenda or {})}
    else:
        require(kind == "employee_review", "unsupported decision type")
        fields = {
            "decision": dict(type="string", enum=["accept", "revise", "wait", "reject"]),
            "summary": dict(type="string"),
            "follow_up": dict(type="string"),
        }
    schema = dict(
        type="object", properties=fields, required=list(fields), additionalProperties=False
    )
    return dict(type="json_schema", json_schema=dict(name=kind, strict=True, schema=schema))


WORK_GUIDANCE = (
    "结合职责和已有承诺，优先考虑临近期限或长期停滞的工作。会后核对与自己有关的纪要。"
    "委托共享助手时讲清本人角色、需要核对的版本和允许的动作。"
    "区分同事的建议、实际承诺与完成结果。先读具体成果，再给出反馈。"
    "证据不足时可以请持有人协助，或说明已核实的范围、缺口和复查安排。"
    "内部讨论和分享文件不授予对外发送或上线的权限。"
    "没有可推进的事项时可以等待并说明条件。project 为空时 follow_up 必须为 null。\n"
)


DISPOSITION_GUIDANCE = (
    "企业工作规范：收到影响本人职责的新信息时，合并同一事项、核对最新版本，"
    "说明信息改变了什么，并明确如何处置。"
    "能推进时，优先在权限内推进已有工作，如更新并分享成果、答复同事或复核反馈。"
    "受阻时说明缺什么、向谁或从哪里核实、何时或在什么条件下复查。"
    "已解决、重复或仅供知悉时说明理由并结束该事项。避免重复询问或无依据地改版。"
    "在现有字段记录判断和仍需跟进的事项。以实际回执为准，不把计划写成已完成。\n"
)


def decide(view, choose, *, structured=False, guided=False, disposition=False):
    guidance = ""
    if "project_progress" in view:
        guidance = (
            "项目目标跨日持续。project_progress 按项目索引你的最近记录和下一步或等待条件，"
            "memory_id 对应 memory 的 id，delegate 仅表示委托过。"
            "即使没有新通知，也可依据岗位、授权与已有线索自行选择推进工作，复用、形成或分享成果，"
            "也可等待或调整计划。指定项目时可附字符串 follow_up，写明下一步或等待什么条件再行动，"
            + (
                "follow_up 为 null 保留原备忘，空串清除。没有指定项目时用 null。\n"
                if structured
                else "省略保留该项目原备忘，空串清除。\n"
            )
        )
    if "handoffs" in view:
        guidance += (
            "handoffs 列出本人的私下往来。 reply_due 等你回复，awaiting_reply 等对方回复，"
            "reply_available 有新回复。可以委托助手查阅、询问、反馈或说明无法提供。"
            "产品组可按日报事件号核对脱敏记录，向来源员工求证影响。询问不授权共享原件或修改组件。\n"
        )
    if "coordination" in view:
        guidance += (
            "coordination.minutes 按项目列出最新会议纪要的版本。可委托助手查阅正文。"
            "根据实际需要，通过邮件、项目消息或共享文档与同事协作，核对对方是否有权读取相关内容。"
            "会议建议和个人备忘不产生承诺。允许暂缓、继续原工作或等待。\n"
        )
    if "archives" in view.get("coordination", {}):
        guidance += (
            "archives 是按申请键列出的档案状态。available 可申请，pending 等待到档，"
            "delivered 已到档可按 ref 读正文。\n"
        )
        if view["coordination"]["improvements"]:
            guidance += (
                "improvements 是你有权处理的会议改进建议。可在相应项目委托助手核对组件、记录评估、暂缓、拒绝或转开发需求。"
                "只有现有配置可实现且你明确决定修改时才可按当前版本发布，发布后凭实际版本登记。会议支持不授权自动发布。\n"
            )
    if view.get("coordination", {}).get("maintenance_window"):
        guidance += (
            "本轮是项目复盘后的可选维护时段。maintenance_window 列出你可处理的建议及可编辑范围。"
            "请按业务紧迫性、实际使用证据和改动影响决定是否安排维护，也可以继续业务或等待。"
            "本人提出的组件改进也可自行评估，与共享经验入库审核分开。"
            "若选择办理，请在对应项目委托中说清建议编号、意图和允许的动作。"
            "配置无法实现的部分可以转开发，不要用修改经验正文来声称修复了程序。\n"
        )
    if product := view.get("employee", {}).get("harness", {}).get("feedback"):
        guidance += (
            "共享助手是内部产品。发现具体使用困难或新增需求时，可在当前业务中委托助手给 "
            "harness.feedback.contacts 的对应维护人发主题以 [Harness] 开头的邮件，"
            "只描述获准分享的现象、预期、影响与版本。业务资料缺失本身不必报障。\n"
        )
        if product["project"] in view["employee"]["projects"]:
            guidance += (
                "在 harness 项目可处理用户反馈、查阅运行日报、核实需求、协调维护和复查变更效果。"
                "发布需由你明确决定，按 can_publish 权限办理。无须为维护而变更。\n"
            )
    if "practice_review" in view.get("employee", {}).get("harness", {}):
        guidance += (
            "项目经验库供团队跨日复用，和个人备忘、单次业务事实分开。你能委托助手查阅已有做法，"
            "也可在工作中发现可复用的经验时提议入库，或不提议。practice_review 列出各项目维护人。"
            "维护人可根据 pending_memory_reviews 查看待审内容并决定发布、拒绝或暂缓；不能自审。"
            "新经验发布后，后续委托可按项目查阅。\n"
        )
    if "requestable_records" in view.get("employee", {}):
        guidance += "requestable_records 是可按项目调取的原始档案目录，pending 表示同事已申请，调取后下一轮进入项目资料。\n"
    raw = choose(
        "你是以下岗位的员工。结合职责、当前信息和同事动态，决定此刻要推进的工作，也可以等待。"
        "summary 和 follow_ups 为个人记录。facts 是当次操作结果，核对具体资料时以对应版本的结果为准。"
        "资料目录和未读通知不代表已读正文。遇到权限不足可向持有人请求协助。"
        "所有业务由共享助手按你的权限办理。返回 JSON，四个字符串字段 action（delegate 或 wait）、"
        "project（所属项目编号，等待时可为空）、request（自然语言委托，等待时为空）、reason（简短业务依据）。"
        + (
            "普通查询、整理和个人草稿设置 review 为 false。"
            if structured
            else "普通查询、整理和个人草稿省略 review。"
        )
        + "共享写入和执行异常会自动复核。"
        "仅当答复涉及需由你本人拍板的重要业务判断时，才额外设置布尔字段 review 为 true。\n"
        + guidance
        + (WORK_GUIDANCE if guided else "")
        + (DISPOSITION_GUIDANCE if disposition else "")
        + encode(view)
    )
    data = json.loads(raw)
    if structured:
        require(
            isinstance(data, dict) and "review" in data and "follow_up" in data,
            "missing structured employee fields",
        )
        if data["follow_up"] is None:
            del data["follow_up"]
    review = data.pop("review", False) if isinstance(data, dict) else False
    keys = ("action", "project", "request", "reason")
    if guidance and isinstance(data, dict) and "follow_up" in data:
        keys += ("follow_up",)
    plan = _decision(data, keys)
    if "follow_up" in plan:
        require(plan["project"] in view["employee"]["projects"], "follow-up requires project")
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
    if shared_change:
        return "shared_change"
    return "requested" if plan.get("review") else None


# Keep only identifiers and outcomes. An operation receipt must never duplicate the
# body of a file, message, suggestion or code review in the employee's memory.
_WRITE_FIELDS = {
    "ref",
    "revision",
    "message_id",
    "recipient",
    "status",
    "message",
    "destination",
    "access",
    "meeting",
    "number",
    "id",
    "commit",
    "branch",
    "state",
    "component",
    "release",
    "proposal",
    "request",
    "ticket",
}


def operation_facts(job):
    """Use the same employee-visible facts for review and future recall, even on errors."""
    checks = []
    receipts = []
    reads, retrieved = Counter(), Counter()
    errors = Counter()
    read_count = 0
    for ordinal, row in enumerate(job["records"], 1):
        op = row.get("interface", row["tool"])
        result = row["result"]
        if not row["ok"]:
            # Group repeated failures only when both the target and cause match.
            args = row.get("args", {})
            target = row.get("requested_ref") or next(
                (
                    args[k]
                    for k in ("ref", "message_id", "recipient", "destination", "number", "ticket")
                    if isinstance(args.get(k), str)
                ),
                None,
            )
            errors[op, target, result.get("error", "Failed")] += 1
        elif is_write(row):
            receipt = {k: v for k, v in result.items() if k in _WRITE_FIELDS}
            receipts.append(dict(ordinal=ordinal, operation=op, result=receipt))
        else:
            read_count += 1
            # A search may return bodies and catalog entries together. Keep the
            # exact body references separate from direct reads and ignore listings.
            if row["tool"] == "search_materials":
                retrieved.update(hit["ref"] for hit in result["hits"] if "content" in hit)
            elif row["tool"] == "test_report":
                checks.append({k: result[k] for k in ("commit", "contract", "status")})
            elif row["tool"] == "read_messages":
                reads.update(
                    item["citation"]
                    for item in result["messages"]
                    if "citation" in item and "text" in item
                )
            elif ref := result.get("ref") or result.get("citation") or result.get("message_id"):
                reads[ref] += 1
    return dict(
        receipts=receipts,
        **({"report_tests": checks} if checks else {}),
        reads=read_count,
        read_refs=dict(reads),
        search_refs=dict(retrieved),
        failures=[
            dict(operation=op, target=target, error=error, count=n)
            for (op, target, error), n in errors.items()
        ],
        error=job.get("error"),
    )


def review_input(view, plan, job):
    visible = dict(
        role=view["employee"]["role"],
        goal=view["employee"]["projects"][plan["project"]]["goal"],
        request=plan["request"],
        answer=job["answer"],
        **operation_facts(job),
        prior_note=view.get("follow_ups", {}).get(plan["project"], ""),
    )
    if "project_progress" in view and "follow_up" in plan:
        visible["planned_follow_up"] = plan["follow_up"]
    return visible


def evaluate(visible, choose, *, disposition=False):
    guidance = (
        "planned_follow_up 是委托时拟定的备忘，请根据实际结果决定保留、修改或清除。\n"
        if "planned_follow_up" in visible
        else ""
    )
    raw = choose(
        "你是委托人。按业务目标判断助手答复。read_refs 记录直接读取，search_refs 记录检索返回的正文。"
        "两者都按具体版本计数，目录和标题不计入。receipts 仅列成功写入。failures 的错误只适用于各自的 target。"
        "按实际结果更新备忘，无需让助手另交操作回执。"
        "返回 JSON，decision（accept、revise、wait 或 reject）、summary（本人判断）、"
        "follow_up（更新后的本项目个人备忘，含仍须跟进的事项，无则为空）均为字符串。\n"
        + guidance
        + (DISPOSITION_GUIDANCE if disposition else "")
        + encode(visible)
    )
    review = _decision(json.loads(raw), ("decision", "summary", "follow_up"))
    require(
        review["decision"] in {"accept", "revise", "wait", "reject"} and review["summary"],
        "invalid evaluation",
    )
    return review
