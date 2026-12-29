"""One project discussion between ordinary work rounds. No generated assignments."""

from collections import Counter
import json
import re

from illustrated_agents import Response

from morpheus.world import ledger
from morpheus.world.disclosure import ACCOUNT
from . import requests, resources
from .actions import build_tools, connected_services
from .assistant import start_job
from .storage import encode, require, set_clock

MODES = ("off", "business", "review")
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


def validate(changes, days, rounds, cfg, boundaries):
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


def _context(db, uid, team):
    role, duty = db.execute("SELECT role,duty FROM employee WHERE id=?", (uid,)).fetchone()
    # Only the speaker sees personal history. Never pass a full company view to the meeting.
    recent = [
        dict(id=i, day=d, summary=summary[:400], follow_up=note)
        for i, d, summary, note in db.execute(
            """SELECT id,day,summary,follow_up FROM experience
                WHERE uid=? AND team=? AND facts IS NOT NULL ORDER BY id DESC LIMIT 3""",
            (uid, team),
        )
    ]
    return dict(id=uid, role=role, duty=duty, recent=recent)


def _valid_text(text, team):
    return (
        isinstance(text, str)
        and text.strip()
        and not ACCOUNT.search(text)
        and "file:personal/" not in text
        and all(scope == team for scope in re.findall(r"(?:doc:|file:project/)([^:\s]+):", text))
    )


def _speak(office, event, stage, uid, public):
    team = event["team"]
    personal = _context(office.db, uid, team)
    frame = dict(
        day=event["day"],
        team=team,
        stage=stage,
        employee=personal,
        requests=requests.visible(office.db, uid).get(team, []),
        previous_minutes=latest(office.db, uid).get(team),
        goal=event["goal"],
        participants=event["participants"],
        discussion=public,
    )
    prompt = (
        "你在参加项目例会。只公开本项目许可分享的信息，不披露私人备忘、账号、其他项目资料。"
        "发言不是工具操作，不能虚构新证据、任务、审批和外部事件。"
        + STEPS[stage]
        + " 返回一个 JSON 对象，text 是简短中文公开发言。\n"
        + encode(frame)
    )
    row = dict(uid=uid, stage=stage, day=event["day"], text="")
    try:
        answer = json.loads(office.ask("meeting", prompt, row))
        require(
            isinstance(answer, dict)
            and set(answer) == {"text"}
            and _valid_text(answer["text"], team),
            "invalid meeting contribution",
        )
        row.update(text=answer["text"].strip())
    except (ValueError, RuntimeError, OSError) as exc:
        row["error"] = type(exc).__name__
    return row


def _publish(office, event, body):
    """The chair authored the text. Submit only that text via the pinned write interface."""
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
                public = [
                    {k: v for k, v in c.items() if k in ("uid", "stage", "text")}
                    for c in ev["contributions"]
                    if c["text"]
                ]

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
            if minutes["text"]:
                ev["job"], ev["minutes_ref"] = _publish(office, ev, minutes["text"])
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
        yield ev
        minute += 30


def summary(db, events, after=0):
    sessions = [e for e in events if e.get("kind") == "meeting" and e["day"] > after]
    statements = [r for e in sessions for r in e["contributions"]]
    return dict(
        scheduled=len(sessions),
        status=dict(Counter(e["status"] for e in sessions)),
        minutes=sum(bool(e["minutes_ref"]) for e in sessions),
        speakers=len({r["uid"] for r in statements if r["text"]}),
        successful=dict(Counter(r["stage"] for r in statements if r["text"])),
        errors=dict(Counter(r["error"] for r in statements if "error" in r)),
        retries=sum(len(r.get("format_retries", ())) for r in statements),
    )
