"""One project discussion between ordinary work rounds. No generated assignments."""

from collections import Counter
import json

from illustrated_agents import Response

from morpheus.world import ledger
from morpheus.world.disclosure import project_text
from . import improvements, resources
from .actions import build_tools, connected_services
from .assistant import start_job
from .storage import COMPONENTS, encode, require, set_clock

MODES = ("off", "business", "review")
GUIDANCE = ("baseline", "meeting", "employee", "both", "disposition")
PURPOSE = {
    "prepare": (
        "目的是决定下一阶段怎样推进项目。对照当前工作日、职责和未结事项，说明自己能推进什么、"
        "缺什么支持。考虑已有成果是否带来新的真实需求，没有依据可维持原计划。"
    ),
    "reply": (
        "看清谁在等谁。对停滞或逾期事项，讨论谁愿意采取哪一步、交付什么、何时复查。"
        "若依赖暂时无法满足，说明能否先给出部分结论或需要谁协调。允许拒绝或暂缓。"
    ),
    "minutes": (
        "请让会后成员能据此行动。按讨论内容归纳下一步、预期成果、参与人和复查时间，"
        "标明哪些是本人表态，哪些仅为建议或尚待确认。未商定的事项留待确认。"
    ),
}
RETROSPECTIVE = (
    "回想使用共享助手时有没有反复出错、重复劳动或协作受阻。区分业务资料缺失与助手本身可改进之处，"
    "只有能举出实例和具体改法才建议调整，使用顺畅时可以不提。"
)
TITLE = "例会纪要-D"
STEPS = {
    "prepare": "先独立思考。简述可共享的项目进展、阻碍或下一步建议。没有新议题可以不提。",
    "reply": "阅读同事的独立发言，按职责质疑、澄清、补充或保留意见。允许维持原状。",
    "minutes": "你是主持人。只根据公开发言记录事实、分歧、未决事项和有依据的建议。"
    "没有新事项可以明确记录。分清建议、本人承诺与已验证结果，不替任何人接受工作或批准变更。",
}


def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS project_session(
        day INTEGER, team TEXT REFERENCES project, meeting INTEGER UNIQUE REFERENCES meeting,
        minutes_ref TEXT UNIQUE, status TEXT, PRIMARY KEY(day,team))""")


def validate(changes, days, rounds, cfg, boundaries, guidance=()):
    previous = 1
    for start, policy in guidance:
        require(
            type(start) is int
            and previous < start <= days
            and start in boundaries
            and policy in GUIDANCE
            and active(changes, start) is not None,
            "invalid guidance boundary",
        )
        previous = start
    if not changes:
        return
    require(
        cfg.get("operations", {}).get("portable")
        and rounds == 2
        and cfg["simulation"].get("decision_format") == "json_schema",
        "meetings require the structured two-round enterprise profile",
    )
    previous = 0
    for start, mode in changes:
        require(
            type(start) is int
            and previous < start <= days
            and start in boundaries
            and mode in MODES,
            "invalid coordination boundary",
        )
        previous = start


def active(changes, day):
    return next((mode for start, mode in reversed(changes) if start <= day), None)


def latest(db, uid):
    """Only the actual minutes version. The assistant must still open it to see the body."""
    return dict(
        db.execute(
            """SELECT team,minutes_ref FROM project_session s
        JOIN group_member USING(team) WHERE uid=? AND minutes_ref IS NOT NULL AND day=(
            SELECT max(day) FROM project_session WHERE team=s.team AND minutes_ref IS NOT NULL)
        ORDER BY team""",
            (uid,),
        )
    )


def _recent_facts(raw, separate_misses):
    """Project only operation names. An empty search is not a failed retrieval service."""
    facts = json.loads(raw)
    misses, failures = [], []
    for row in facts["failures"]:
        if separate_misses and row.get("error") in (
            "No matching shared memory",
            "No matching readable materials",
        ):
            misses.append(row["operation"])
        else:
            failures.append(row["operation"])
    return dict(
        operations=[v["operation"] for v in facts["receipts"]],
        failures=failures,
        **({"no_matches": misses} if misses else {}),
    )


def _context(db, uid, team, *, separate_misses=False):
    role, duty = db.execute("SELECT role,duty FROM employee WHERE id=?", (uid,)).fetchone()
    # Only the speaker sees personal history. Never pass a full company view to the meeting.
    recent = [
        dict(
            id=i,
            day=d,
            summary=summary[:400],
            follow_up=note,
            **_recent_facts(facts, separate_misses),
        )
        for i, d, summary, note, facts in db.execute(
            """SELECT id,day,summary,follow_up,facts FROM experience
                WHERE uid=? AND team=? AND facts IS NOT NULL ORDER BY id DESC LIMIT 3""",
            (uid, team),
        )
    ]
    return dict(id=uid, role=role, duty=duty, recent=recent)


def _agenda(db, frame):
    """Use real past work for a suggestion, and existing grants for a peer opinion."""
    employee = frame["employee"]
    ids = [r["id"] for r in employee["recent"]]
    if frame["stage"] == "prepare" and ids:
        return (
            "proposal",
            dict(component=sorted(COMPONENTS), basis=ids, problem=None, change=None),
            (
                "text 先讨论业务。proposal 可为 null。只有确实想改进共享助手时才单独填写，"
                "problem 写本人使用助手遇到的具体局限，change 写组件本身应当怎样改，"
                "component 选该组件，basis 引用自己 recent 中的记录 id。"
                "业务缺陷、催办或缺少业务资料本身不算助手改进。没有明确修改建议就填 null。"
            ),
        )
    if frame["stage"] == "reply":
        grants = {
            r[0]
            for r in db.execute("SELECT name FROM publisher WHERE employee=?", (employee["id"],))
        }
        peers = [
            r["uid"]
            for r in frame["discussion"]
            if r.get("component") in grants and r["uid"] != employee["id"]
        ]
        if peers:
            return (
                "opinion",
                dict(author=peers, decision=["accept", "decline", "defer"], rationale=None),
                (
                    "可按维护权限对一名同事的改进建议给出看法，opinion 填作者编号和支持、拒绝或暂缓，"
                    "rationale 说明对该组件修改的具体理由。只讨论业务时填 null。发言不执行变更，正式发布须另外核实并办理。"
                ),
            )
    return None, {}, ""


def _optional(fields):
    choices = {
        k: dict(type="string")
        if v is None
        else dict(type="string" if isinstance(v[0], str) else "integer", enum=v)
        for k, v in fields.items()
    }
    return dict(
        anyOf=[
            dict(
                type="object", properties=choices, required=list(fields), additionalProperties=False
            ),
            dict(type="null"),
        ]
    )


def _public(row):
    # A private experience id is only a provenance check, not a shared reference.
    result = {k: row[k] for k in ("uid", "stage", "text", "opinion") if k in row}
    if "proposal" in row:
        result.update({k: row["proposal"][k] for k in ("component", "problem", "change")})
    return result


def _speak(office, event, stage, uid, public):
    team = event["team"]
    frame = dict(
        day=event["day"],
        team=team,
        stage=stage,
        employee=dict(id=uid),
        goal=event["goal"],
        participants=event["participants"],
        discussion=public,
    )
    if stage != "minutes":
        frame.update(
            employee=_context(
                office.db, uid, team, separate_misses=getattr(office, "meeting_results", False)
            ),
            previous_minutes=latest(office.db, uid).get(team),
        )
    key, choices, guidance = None, {}, ""
    if event["mode"] == "review" and stage != "minutes":
        key, choices, guidance = _agenda(office.db, frame)
    if office.guidance in ("meeting", "both"):
        guidance = PURPOSE[stage] + guidance
        if key == "proposal":
            guidance += RETROSPECTIVE
    if getattr(office, "enterprise", False) and stage != "minutes":
        frame["archives"] = office.archives(uid, team)
        guidance += "archives 是档案申请记录，delivered 的 ref 已到档，核对内容请查阅该版本。"
    if getattr(office, "project_state", False) and stage != "minutes":
        if event["mode"] == "review" and stage == "prepare":
            if pending := improvements.pending(office.db, uid).get(team):
                frame["improvements"] = pending
                guidance += (
                    "improvements 为上次会议留给你的待处理建议。可回顾现状、是否能通过配置实现或需要开发，"
                    "还未决定可暂缓。不要把原建议重复登记为新提议。具体处置由会后另行决定。"
                )
    if getattr(office, "information", False) and stage == "prepare":
        from morpheus.world.information import pending

        local = pending(office.db, uid).get(team, [])
        frame["private_follow_ups"] = dict(Counter(r["role"] for r in local))
        guidance += "private_follow_ups 仅供本人参考，计数不代表工作完成或同意公开。"
    if team == getattr(office, "product", None) and stage != "minutes":
        frame["usage_catalog"] = [
            dict(ref=ref, title=title)
            for ref, title in office.db.execute(
                """SELECT p.ref,m.title FROM business_publication p JOIN accessible m USING(ref)
                   WHERE p.team=? AND p.stream='product/usage' AND m.employee=?
                   ORDER BY p.day DESC LIMIT 3""",
                (team, uid),
            )
        ]
        guidance += (
            "讨论全员共享助手的使用反馈、维护取舍、分工和后续验证。usage_catalog 只是日报目录，"
            "仅以实际核实过的内容发言。不要把无匹配或其他业务项目的问题直接归因于助手。"
        )
    agenda = {key: _optional(choices)} if key else {}
    prompt = (
        "你在参加项目例会。只公开本项目许可分享的信息，不披露私人备忘、账号、非全组可读的资料引用，省略私有或部门文件路径。"
        "发言不是工具操作，不能虚构新证据、任务、审批和外部事件。"
        + STEPS[stage]
        + guidance
        + " 返回一个 JSON 对象，text 是简短中文公开发言。\n"
        + encode(frame)
    )
    row = dict(uid=uid, stage=stage, day=event["day"], text="")
    try:
        answer = json.loads(office.ask("meeting", prompt, row, agenda=agenda))
        require(
            isinstance(answer, dict)
            and set(answer) == {"text", *agenda}
            and project_text(office.db, team, answer["text"]),
            "invalid meeting contribution",
        )
        if key and answer[key] is not None:
            detail = answer[key]
            require(
                isinstance(detail, dict)
                and detail.keys() == choices.keys()
                and all(
                    project_text(office.db, team, detail[k])
                    if v is None
                    else type(detail[k]) is type(v[0]) and detail[k] in v
                    for k, v in choices.items()
                ),
                "invalid proposal evidence or reviewer",
            )
            if getattr(office, "enterprise", False):
                require(
                    all(len(detail[k]) <= 1024 for k, v in choices.items() if v is None),
                    "oversized suggestion or opinion",
                )
            row[key] = detail
        row.update(text=answer["text"].strip())
    except (ValueError, RuntimeError, OSError) as exc:
        row["error"] = type(exc).__name__
    return row


def _publish(office, event, body):
    """Send the minutes and any attributed appendix through the pinned write interface."""
    team, day, uid = event["team"], event["day"], event["uid"]
    token = f"M{day}-{team}-minutes-{uid}"
    pin, job = start_job(office.db, uid, team, token, "保存主持人确认的项目例会纪要")
    job.update(prompt_observed=False, answer=body)
    definition = pin["components"]["Tool"]["definition"]
    definition.update(connected_services(definition, (office.svc.collab,), None))

    def record(start):
        office.tape.tool_completed(job, start)
        ledger.record_latest(office.db, job, day, 1)

    tools = build_tools(
        office.db, pin, job["records"], extensions=(office.svc.collab,), on_action=record
    )
    if "write" not in tools.registry:
        job["error"] = "CollaborationUnavailable"
        return job, None
    title = TITLE + str(day)
    base = office.db.execute(
        "SELECT coalesce(max(revision),0) FROM shared_doc WHERE team=? AND title=?", (team, title)
    ).fetchone()[0]
    args = dict(ref=resources.doc_ref(team, title, base), text=body)
    tools.execute(Response(content="", tool_call={"tool": "write", "kwargs": args}))
    [row] = job["records"]
    return job, row["result"].get("ref") if row["ok"] else None


def hold(office, scheduler, roster, day, mode):
    if mode == "off" or day % 3:
        return
    collab, db = office.svc.collab, office.db
    minute = 600
    teams = db.execute("SELECT team,lead,goal FROM project ORDER BY team").fetchall()
    for team, lead, goal in teams:
        members = sorted(collab.members(team))
        if not set(members) <= set(roster):
            continue
        office.tape.actor = None
        book = next(t for t in collab.tools(lead, scheduled=True) if t.__name__ == "book_meeting")
        title = "项目例会 · " + team
        confirmation = book(team, str(day), str(minute), "25", title)
        ev = dict(
            kind="meeting",
            day=day,
            round=1,
            minute=minute,
            uid=lead,
            team=team,
            goal=goal,
            participants=members,
            mode=mode,
            contributions=[],
            meeting=confirmation.get("meeting"),
            minutes_ref=None,
            status="conflict",
            view_seq=db.execute("SELECT coalesce(max(seq),0) FROM service_action").fetchone()[0],
        )
        set_clock(db, day, minute)
        if "error" in confirmation:
            require(confirmation["error"] == "Calendar conflict", "unconfirmed project meeting")
        else:
            for stage in STEPS:
                public = [_public(c) for c in ev["contributions"] if c["text"]]

                def speak(uid, *_):
                    return _speak(office, ev, stage, uid, public)

                speakers = [lead] if stage == "minutes" else members
                rows = list(
                    scheduler.round(
                        speakers, speak, day, 1, minute, prefix=f"M{day}-{team}-{stage}"
                    )
                )
                ev["contributions"].extend(sorted(rows, key=lambda r: r["uid"]))
            minutes = ev["contributions"][-1]
            if getattr(office, "enterprise", False) and (
                appendix := improvements.appendix(ev["contributions"])
            ):
                ev["improvement_appendix"] = appendix
            if minutes["text"]:
                body = minutes["text"] + ev.get("improvement_appendix", "")
                ev["job"], ev["minutes_ref"] = _publish(office, ev, body)
            ev["status"] = (
                "held"
                if ev["minutes_ref"] and not any("error" in r for r in ev["contributions"])
                else "meeting_error"
            )
        office.tape.actor = None
        with db:
            db.execute(
                "INSERT INTO project_session VALUES (?,?,?,?,?)",
                (day, team, ev["meeting"], ev["minutes_ref"], ev["status"]),
            )
            if "improvement_appendix" in ev:
                improvements.record(db, ev)
        yield ev
        minute += 30


def summary(db, events, after=0):
    sessions = [e for e in events if e.get("kind") == "meeting" and e["day"] > after]
    statements = [r for e in sessions for r in e["contributions"]]
    return dict(
        scheduled=len(sessions),
        suggestions=dict(
            Counter(r["proposal"]["component"] for r in statements if "proposal" in r)
        ),
        opinions=dict(Counter(r["opinion"]["decision"] for r in statements if "opinion" in r)),
        status=dict(Counter(e["status"] for e in sessions)),
        minutes=sum(bool(e["minutes_ref"]) for e in sessions),
        speakers=len({r["uid"] for r in statements if r["text"]}),
        successful=dict(Counter(r["stage"] for r in statements if r["text"])),
        errors=dict(Counter(r["error"] for r in statements if "error" in r)),
        retries=sum(len(r.get("format_retries", ())) for r in statements),
    )
