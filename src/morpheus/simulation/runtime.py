"""Round-based employees. No workflow router or automatic assignment of work."""

from collections import Counter
import json
import random

from morpheus.world import (
    arrivals,
    business_sources,
    casework,
    events as business_events,
    feedback,
    information,
    ledger,
    provenance,
    product,
)
from . import employees, experience, improvements, meetings
from .assistant import delegate
from .maintenance import Maintenance
from .recording import AssistantTurns
from .reporting import Reporting
from .scheduler import Scheduler
from .snapshot import _meta
from .storage import encode, require, set_clock, state


def initialize(db, incident, proposals):
    if incident:
        business_events.install(db)
        casework.install(db)
    else:
        provenance.install(db)
    ledger.install(db)
    if proposals:
        experience.install(db)
    db.executescript("""
        CREATE TABLE experience(id INTEGER PRIMARY KEY,uid TEXT REFERENCES employee,
              team TEXT,day INTEGER,minute INTEGER,summary TEXT,follow_up TEXT,facts TEXT);
        CREATE TABLE notification(id INTEGER PRIMARY KEY,uid TEXT REFERENCES employee,
              sender TEXT,description TEXT,seen INTEGER DEFAULT 0);
    """)


def notice_lead(db, roster, notice):
    """Resolve the recipient from the snapshot, never from a model-generated address."""
    require(
        isinstance(notice, (tuple, list))
        and len(notice) == 2
        and all(isinstance(s, str) and s.strip() for s in notice),
        "expected a project and a nonempty notice",
    )
    row = db.execute(
        """SELECT lead FROM project JOIN group_member USING(team)
           WHERE team=? AND uid=lead""",
        (notice[0],),
    ).fetchone()
    require(row and row[0] in roster, "project lead is not in the active roster")
    return row[0]


def changes(db, row, *, review_receipts=False):
    """Deliver metadata as soon as a service commits, without assigning work."""
    actor = row["employee"]
    if not row["ok"]:
        return
    result = row["result"]
    if row["kind"] == "Gitea" and row["tool"] in {
        "open_issue",
        "open_pull",
        "comment_issue",
        "review_pull",
        "commit_code",
    }:
        recipients = [
            r[0] for r in db.execute("SELECT uid FROM account WHERE service='Gitea' ORDER BY uid")
        ]
        visible = {
            k: v
            for k, v in result.items()
            if k in {"number", "assignees", "state", "branch", "commit"}
        }
    elif row["tool"] == "review_memory" and _meta(db, "normal_config").get("operations", {}).get(
        "learning"
    ):
        recipients = []
        visible = {"team": result["team"], "release": result["release"], "component": "Memory"}
        if result["release"]:
            recipients = [
                r[0]
                for r in db.execute(
                    "SELECT uid FROM group_member WHERE team=? ORDER BY uid", (result["team"],)
                )
            ]
        elif review_receipts:
            recipients = [result["author"]]
        if review_receipts:
            visible.update(proposal=result["proposal"], status=result["status"])
    elif row["tool"] == "share_workspace":
        recipients = [result["recipient"]]
        visible = result
    else:
        return
    with db:
        db.executemany(
            "INSERT INTO notification(uid,sender,description) VALUES(?,?,?)",
            [
                (u, actor, encode({row.get("interface", row["tool"]): visible}))
                for u in recipients
                if u != actor
            ],
        )


class Office:
    def __init__(self, db, svc, tape, engine=None):
        self.db, self.svc, self.tape, self.engine = db, svc, tape, engine
        cfg = _meta(db, "normal_config")
        self.settings = cfg["simulation"]
        self.structured = self.settings.get("decision_format") == "json_schema"
        self.receipts_from = None
        self.coordination = None
        self.guidance = None
        self.enterprise = False
        self.fresh_context = False
        self.project_state = False
        self.support = False
        self.random = random.Random(cfg["enterprise"]["seed"])
        self.staff = dict(db.execute("SELECT uid,capacity FROM staff ORDER BY uid"))
        self.incident = "world" in cfg
        self.growth = cfg.get("growth")
        self.proposals = self.settings.get("memory_proposals", False)
        self.ops = cfg.get("operations", {})
        self.product = self.ops.get("harness_project")
        self.feedback = "feedback" in self.ops
        self.information = self.ops.get("information_flow", False)
        self.completed = 0
        if tape.parent is not None:
            self.completed = tape.parent["options"]["days"]
            require(self.ops.get("portable") and state(db)["day"] == self.completed, "wrong day")
        else:
            if self.growth:
                arrivals.install(db)
            initialize(db, self.incident, self.proposals)
            if self.feedback:
                feedback.install(db)
            if self.information:
                information.install(db)
        self.extensions = [*svc.extensions, Maintenance(db)]
        if self.incident:
            self.extensions.append(casework.Casework(db))

    def ask(self, kind, prompt, event, *, agenda=None):
        if not self.structured:
            return self.tape.call(kind, prompt, lambda: self.engine.choose(prompt))
        fmt = employees.decision_format(kind, agenda=agenda)

        def request():
            return self.tape.call(
                kind, [prompt, fmt], lambda: self.engine.choose(prompt, response_format=fmt)
            )

        raw = request()
        if self.format_retry_from is not None and event["day"] >= self.format_retry_from:
            try:
                json.loads(raw)
            except json.JSONDecodeError:
                # Discard the whole malformed envelope. Never pick a fragment, change
                # the observation, retry a valid choice, or repeat an assistant action.
                event.setdefault("format_retries", []).append(kind)
                return request()
        return raw

    def archives(self, uid, team=None):
        return {
            key: row
            for key, row in feedback.status(self.db, self.ops["feedback"], uid).items()
            if team is None or row["project"] == team
        }

    def coordination_view(self, uid):
        data = dict(minutes=meetings.latest(self.db, uid))
        if self.enterprise:
            data.update(
                archives=self.archives(uid), improvements=improvements.pending(self.db, uid)
            )
        return data

    def step(self, uid, day, turn, minute):
        db = self.db
        event = dict(uid=uid, day=day, round=turn, minute=minute)
        if any(
            m["minute"] <= minute < m["minute"] + m["duration"]
            for m in self.svc.collab.calendar(uid, day)
        ):
            return dict(event, status="busy")
        if minute - 540 >= self.staff[uid]:
            return dict(event, status="off_duty")
        updates = business_events.notices(db, uid, day, turn) if self.incident else []
        if self.growth:
            updates = arrivals.notices(db, uid, day, turn)
        view = employees.observe(db, self.svc, uid, updates)
        if self.coordination:
            view["coordination"] = self.coordination_view(uid)
            if self.support and self.coordination == "review" and turn == 2:
                pending = view["coordination"]["improvements"]
                window = improvements.after_review(db, pending, day)
                if window:
                    view["coordination"]["maintenance_window"] = window
        if self.information:
            view["handoffs"] = information.pending(db, uid)
        if self.incident:
            view["findings"] = casework.register(db, uid)
        if self.proposals and (pending := experience.pending(db, uid)):
            view["notifications"]["pending_memory_reviews"] = pending
        event["view_seq"] = db.execute(
            "SELECT coalesce(max(seq),0) FROM service_action"
        ).fetchone()[0]
        event["view"] = view
        try:
            plan = employees.decide(
                view,
                lambda p: self.ask("employee", p, event),
                structured=self.structured,
                guided=self.guidance in ("employee", "both"),
                disposition=self.guidance == "disposition",
            )
        except (ValueError, RuntimeError, OSError) as exc:
            return dict(event, status="decision_error", error=type(exc).__name__)
        event["plan"] = plan
        with db:
            db.executemany(
                "UPDATE notification SET seen=1 WHERE uid=? AND id=?",
                [(uid, row["id"]) for row in view["notifications"]["changes"]],
            )
        team = plan["project"]
        if plan["action"] == "wait":
            employees.remember(db, uid, team, plan["reason"], plan.get("follow_up"))
            return dict(event, status="wait")
        delegation = f"D{day}-R{turn}-{uid}"
        extensions = list(self.extensions)
        observations = [encode(view[k]) for k in ("notifications", "findings") if k in view]
        if self.information:
            extensions.append(
                information.Information(
                    db,
                    team,
                    delegation,
                    self.product,
                    mounted={"Files", *(svc.name for svc in extensions)},
                )
            )
            observations.append(
                encode(
                    dict(
                        handoffs=information.pending(db, uid).get(team, []),
                        scope="list_information 仅列目录。询问、回复和脱敏事件按精确版本用 read_information 打开。"
                        "文档仍用 read。ask_information 可向同组同事询问，或用 harness 提交脱敏反馈。"
                        "核实产品事件影响可用 source 转询本人。reply_information 可以答复、拒绝或报告未知。"
                        "此类往来不改变访问权限。",
                    )
                )
            )
        if self.coordination:
            # A colleague can update the project during the employee's model turn.
            # Keep the employee observation intact and refresh only the assistant's context.
            visible = self.coordination_view(uid) if self.fresh_context else view["coordination"]
            context = dict(minutes=visible["minutes"].get(team))
            if self.enterprise:
                extensions.append(improvements.Review(db, team, delegation))
                context.update(
                    archives={k: r for k, r in visible["archives"].items() if r["project"] == team},
                    archive_scope="delivered 表示档案已到，按 ref 读正文，不重复申请。",
                    improvements=visible["improvements"].get(team, []),
                )
            if team == self.product:
                context["product_controls"] = improvements.editable(
                    view["employee"]["harness"]["can_publish"]
                )
                context["product_scope"] = (
                    "组件发布仅在员工明确要求时按授权办理，"
                    "通过 inspect_component 核对实际基版和定义，保留无关配置。发布结果以回执为准。"
                )
            if self.support and context.get("improvements"):
                context["editable"] = improvements.controls(context["improvements"])
                context["maintenance_scope"] = (
                    "当前项目会议建议可由获授权的提议人本人评估。维护决定与共享经验入库审核分开。"
                    "仅在明确受托时办理。维护前 inspect_component 查看现有定义，"
                    "发布时保留无关字段并使用实际基版。review_improvement 只登记决定及理由，"
                    "id 和 base 分别是建议编号和修订号，登记 published 还须给实际新版本 release。"
                )
            observations.append(encode(context))
        if self.feedback:
            extensions.append(
                feedback.Records(db, self.ops["feedback"], team, traceable=self.enterprise)
            )
        if self.proposals:
            extensions.append(experience.Experience(db, delegation))

        def commit(job, started):
            self.tape.tool_completed(job, started)
            ledger.record_latest(db, job, day, turn)
            if self.information:
                product.capture(db, self.product, day, job, len(job["records"]))
            if self.feedback:
                feedback.queue(db, self.ops, job["records"][-1], len(job["records"]))
            changes(
                db,
                job["records"][-1],
                review_receipts=self.receipts_from is not None and day >= self.receipts_from,
            )

        def incoming():
            initial = view["notifications"]
            latest = employees.inbox(db, self.svc, uid)
            return {
                k: delta
                for k, rows in latest.items()
                if (delta := [r for r in rows if r not in initial[k]])
            }

        job = delegate(
            db,
            uid,
            plan["request"],
            delegation,
            AssistantTurns(self.engine, self.tape),
            work_id=team,
            mail=self.svc.mail,
            on_action=commit,
            incoming=incoming,
            extensions=extensions,
            observations=observations,
        )
        event["job"] = {k: v for k, v in job.items() if k not in ("transcript", "execution")}
        reason = employees.review_reason(plan, job)
        if not reason:
            # This is an assistant response, not an employee acceptance or a verified finding.
            employees.remember(
                db,
                uid,
                team,
                "助手答复（尚未复核）" + job["answer"][:1200],
                plan.get("follow_up"),
                job=job,
            )
            return dict(event, status="returned")
        event["review_reason"] = reason
        event["review_input"] = employees.review_input(view, plan, job)
        try:
            review = employees.evaluate(
                event["review_input"],
                lambda p: self.ask("employee_review", p, event),
                disposition=self.guidance == "disposition",
            )
        except (ValueError, RuntimeError, OSError) as exc:
            # Confirmed writes still stand. Never synthesize a new assignment or repeat a side effect.
            employees.remember(db, uid, team, "复核未完成。", plan.get("follow_up"), job=job)
            return dict(event, status="review_error", error=type(exc).__name__)
        employees.remember(db, uid, team, review["summary"], review["follow_up"], job=job)
        return dict(
            event, status="assistant_error" if job.get("error") else "reviewed", review=review
        )

    def run(
        self,
        days,
        rounds,
        roster,
        *,
        workers=None,
        observer=None,
        project_notice=None,
        notices=(),
        branch_materials=(),
        review_receipts_from=None,
        format_retry_from=None,
        day_end=None,
        coordination=(),
        guidance=(),
        enterprise_from=None,
        fresh_context_from=None,
        project_state_from=None,
        meeting_results_from=None,
        support_from=None,
        evidence_scope_from=None,
    ):
        require(
            type(days) is int
            and 1 <= days <= self.settings["days"]
            and type(rounds) is int
            and 1 <= rounds <= self.settings["rounds_per_day"],
            "invalid horizon",
        )
        require(
            roster and len(set(roster)) == len(roster) and set(roster) <= self.staff.keys(),
            "invalid employee selection",
        )
        arrivals.check_horizon(self.growth, days, rounds)
        if self.growth:
            calendar = arrivals.schedule(self.growth, days, ongoing_from=enterprise_from)
            if support_from is not None:
                calendar.extend(business_sources.schedule(self.db, calendar, support_from, days))
            calendar.extend(branch_materials)
        for service in self.extensions:
            if isinstance(service, Reporting):
                service.sample_checks_from = evidence_scope_from if self.growth else None
        if workers is None:
            workers = self.settings.get("workers", 1)
        require(type(workers) is int and workers >= 1, "invalid worker count")
        require(days > self.completed, "no additional days")
        self.receipts_from = review_receipts_from
        require(
            format_retry_from is None
            or (
                self.structured
                and type(format_retry_from) is int
                and 1 <= format_retry_from <= days
            ),
            "invalid format retry protocol",
        )
        self.format_retry_from = format_retry_from
        scheduled = {}
        for day, team, body in notices:
            require(
                type(day) is int and 1 < day <= days and day not in scheduled, "invalid notice date"
            )
            scheduled[day] = (notice_lead(self.db, roster, [team, body]), body)
        if project_notice is not None and not self.completed:
            uid = notice_lead(self.db, roster, project_notice)
            # Reserve zero so the ordinary service notifications still start at one.
            with self.db:
                self.db.execute(
                    "INSERT INTO notification(id,uid,sender,description) VALUES(0,?,NULL,?)",
                    (uid, project_notice[1]),
                )
        events = []

        def record(event):
            events.append(event)
            if observer is not None:
                observer(event)

        with Scheduler(self.tape, min(workers, len(roster))) as scheduler:
            for day in range(1, days + 1):
                if day > self.completed:
                    mode = meetings.active(coordination, day)
                    if mode and self.coordination is None:
                        meetings.install(self.db)
                    self.coordination = mode
                    self.guidance = meetings.active(guidance, day)
                    self.support = support_from is not None and day >= support_from
                    self.meeting_results = (
                        meeting_results_from is not None and day >= meeting_results_from
                    )
                    self.project_state = (
                        project_state_from is not None and day >= project_state_from
                    )
                    self.fresh_context = (
                        fresh_context_from is not None and day >= fresh_context_from
                    )
                    if (
                        enterprise_from is not None
                        and day >= enterprise_from
                        and not self.enterprise
                    ):
                        self.enterprise = True
                        improvements.install(self.db)
                        if day == enterprise_from and day > 1:
                            prior = (
                                self.tape.parent["run"]["events"] if self.tape.parent else events
                            )
                            # A pre-upgrade vote is evidence of a suggestion, never approval.
                            with self.db:
                                for session in prior:
                                    if session.get("kind") == "meeting":
                                        improvements.record(self.db, session)
                if day in scheduled and day > self.completed:
                    with self.db:
                        self.db.execute(
                            "INSERT INTO notification(id,uid,sender,description) VALUES(?,?,NULL,?)",
                            (-day, *scheduled[day]),
                        )
                for turn in range(1, rounds + 1):
                    order = sorted(roster)
                    self.random.shuffle(order)
                    if day <= self.completed:
                        # Advance only the private roster RNG. No past business action runs again.
                        continue
                    minute = 540 + (turn - 1) * self.settings["work_minutes"] // rounds
                    set_clock(self.db, day, minute)
                    if self.incident:
                        business_events.advance(self.db, day, turn)
                    if self.growth:
                        arrivals.advance(self.db, calendar, day, turn)
                    if self.product and turn == 1 and day > 1:
                        previous = (
                            self.tape.parent["run"]["events"]
                            if self.completed and day == self.completed + 1
                            else events
                        )
                        with self.db:
                            arrivals.publish(
                                self.db,
                                product.report(
                                    self.product, day, previous, information=self.information
                                ),
                                day,
                                turn,
                            )
                    if self.feedback:
                        feedback.advance(self.db, day, turn)
                    for event in scheduler.round(order, self.step, day, turn, minute):
                        record(event)
                    if self.coordination and turn == 1:
                        for event in meetings.hold(self, scheduler, roster, day, self.coordination):
                            record(event)
                if day_end is not None and day > self.completed:
                    day_end(day, events)
        return events


def summarize(db, events):
    jobs = [e["job"] for e in events if "job" in e]
    records = [r for j in jobs for r in j["records"]]
    require(
        db.execute("SELECT count(*) FROM service_action").fetchone()[0] == len(records),
        "incomplete service ledger",
    )
    pins = {i: (u, t, v) for i, u, t, v in db.execute("SELECT * FROM harness_delegation")}
    require(
        len(pins) == len(jobs) and not db.execute("PRAGMA foreign_key_check").fetchone(),
        "broken ledger",
    )
    for job in jobs:
        keys = ("employee", "work_id", "release")
        require(
            pins[job["delegation_id"]] == tuple(job[k] for k in keys)
            and db.execute(
                "SELECT 1 FROM group_member WHERE uid=? AND team=?",
                (job["employee"], job["work_id"]),
            ).fetchone(),
            "incorrect project identity",
        )
        for row in job["records"]:
            require(
                all(row[k] == job[k] for k in (*keys, "delegation_id"))
                and row["revision"] == job["revisions"][row["component"]],
                "incorrect component identity",
            )
    extra = {}
    if any(e.get("kind") == "meeting" for e in events):
        extra["meetings"] = meetings.summary(db, events)
        events = [e for e in events if e.get("kind") != "meeting"]
        jobs = [e["job"] for e in events if "job" in e]
        records = [r for j in jobs for r in j["records"]]
    return dict(
        **extra,
        opportunities=len(events),
        status=dict(Counter(e["status"] for e in events)),
        delegates=sorted({j["employee"] for j in jobs}),
        delegations=len(jobs),
        review_reasons=dict(Counter(e["review_reason"] for e in events if "review_reason" in e)),
        returned_without_review=sum(e["status"] == "returned" for e in events),
        no_tool=sum(not j["records"] and not j.get("error") for j in jobs),
        observed_prompts=sum(j["prompt_observed"] for j in jobs),
        calls=len(records),
        tools=dict(Counter(r["tool"] for r in records)),
        confirmed=sum(r["ok"] for r in records),
        components=dict(Counter(r["component"] for r in records if r["ok"])),
        employee_reviews=dict(Counter(e["review"]["decision"] for e in events if "review" in e)),
    )
