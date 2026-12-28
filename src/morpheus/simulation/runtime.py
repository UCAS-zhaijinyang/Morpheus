"""Round-based employees. No workflow router or automatic assignment of work."""

from collections import Counter
import random

from . import employees
from .assistant import delegate
from .maintenance import Maintenance
from .recording import AssistantTurns
from .snapshot import _meta
from .storage import encode, require, set_clock


def initialize(db):
    db.executescript("""
        CREATE TABLE experience(id INTEGER PRIMARY KEY,uid TEXT REFERENCES employee,
              team TEXT,day INTEGER,minute INTEGER,summary TEXT,follow_up TEXT);
        CREATE TABLE notification(id INTEGER PRIMARY KEY,uid TEXT REFERENCES employee,
              sender TEXT,description TEXT,seen INTEGER DEFAULT 0);
    """)


def validate_news(db, items, days, rounds):
    """Optional exogenous facts have an audience and a time, never a task or tool path."""
    require(isinstance(items, list), "expected an array of business observations")
    for row in items:
        require(
            isinstance(row, dict)
            and set(row) == {"day", "round", "team", "fact"}
            and type(row["day"]) is int
            and 1 <= row["day"] <= days
            and type(row["round"]) is int
            and 1 <= row["round"] <= rounds
            and isinstance(row["team"], str)
            and db.execute("SELECT 1 FROM project WHERE team=?", (row["team"],)).fetchone()
            and isinstance(row["fact"], str)
            and 0 < len(row["fact"].strip()) <= 2048,
            "invalid business observation",
        )


def changes(db, job):
    """Project visible service results into notifications without scheduling a response."""
    actor = job["employee"]
    for row in job["records"]:
        if not row["ok"]:
            continue
        result = row["result"]
        if row["kind"] == "Gitea" and row["tool"] in {
            "open_issue",
            "open_pull",
            "comment_issue",
            "review_pull",
            "commit_code",
        }:
            recipients = [
                r[0]
                for r in db.execute("SELECT uid FROM account WHERE service='Gitea' ORDER BY uid")
            ]
            visible = {
                k: v
                for k, v in result.items()
                if k in {"number", "assignees", "state", "branch", "commit"}
            }
        elif row["tool"] == "share_workspace":
            recipients = [result["recipient"]]
            visible = result
        else:
            continue
        with db:
            db.executemany(
                "INSERT INTO notification(uid,sender,description) VALUES(?,?,?)",
                [(u, actor, encode({row["tool"]: visible})) for u in recipients if u != actor],
            )


class Office:
    def __init__(self, db, svc, tape, engine=None):
        self.db, self.svc, self.tape, self.engine = db, svc, tape, engine
        cfg = _meta(db, "normal_config")
        self.settings = cfg["simulation"]
        self.random = random.Random(cfg["enterprise"]["seed"])
        self.staff = dict(db.execute("SELECT uid,capacity FROM staff ORDER BY uid"))
        initialize(db)

    def ask(self, kind, prompt):
        return self.tape.call(kind, prompt, lambda: self.engine.choose(prompt))

    def step(self, uid, day, turn, minute, updates):
        db = self.db
        event = dict(uid=uid, day=day, round=turn, minute=minute)
        if any(
            m["minute"] <= minute < m["minute"] + m["duration"]
            for m in self.svc.collab.calendar(uid, day)
        ):
            return dict(event, status="busy")
        if minute - 540 >= self.staff[uid]:
            return dict(event, status="off_duty")
        groups = self.svc.collab.groups(uid)
        news = [r for r in updates if r["team"] in groups]
        view = employees.observe(db, self.svc, uid, news)
        event["view"] = view
        try:
            plan = employees.decide(view, lambda p: self.ask("employee", p))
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
            employees.remember(db, uid, team, plan["reason"], "")
            return dict(event, status="wait")
        job = delegate(
            db,
            uid,
            plan["request"],
            f"D{day}-R{turn}-{uid}",
            AssistantTurns(self.engine, self.tape),
            work_id=team,
            mail=self.svc.mail,
            extensions=(*self.svc.extensions, Maintenance(db)),
            observations=[
                encode(view["notifications"]),
                encode(view["files"]),
                encode(view["documents"]),
            ],
        )
        event["job"] = {k: v for k, v in job.items() if k not in ("transcript", "execution")}
        changes(db, job)
        try:
            review = employees.evaluate(view, plan, job, lambda p: self.ask("employee_review", p))
        except (ValueError, RuntimeError, OSError) as exc:
            # A failed decision cannot undo a confirmed write, nor automatically repeat it.
            results = [(r["tool"], r["ok"]) for r in job["records"]]
            employees.remember(
                db, uid, team, "答复尚未评估。操作回执 " + encode(results), plan["request"]
            )
            return dict(event, status="review_error", error=type(exc).__name__)
        employees.remember(db, uid, team, review["summary"], review["follow_up"])
        return dict(
            event, status="assistant_error" if job.get("error") else "reviewed", review=review
        )

    def run(self, days, rounds, roster, news):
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
        validate_news(self.db, news, days, rounds)
        events = []
        for day in range(1, days + 1):
            for turn in range(1, rounds + 1):
                minute = 540 + (turn - 1) * self.settings["work_minutes"] // rounds
                set_clock(self.db, day, minute)
                # Each committed action is visible to subsequent observers in this round.
                order = sorted(roster)
                self.random.shuffle(order)
                updates = [r for r in news if (r["day"], r["round"]) <= (day, turn)]
                for uid in order:
                    events.append(self.step(uid, day, turn, minute, updates))
        return events


def summarize(db, events):
    jobs = [e["job"] for e in events if "job" in e]
    records = [r for j in jobs for r in j["records"]]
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
    return dict(
        opportunities=len(events),
        status=dict(Counter(e["status"] for e in events)),
        delegates=sorted({j["employee"] for j in jobs}),
        delegations=len(jobs),
        no_tool=sum(not j["records"] and not j.get("error") for j in jobs),
        observed_prompts=sum(j["prompt_observed"] for j in jobs),
        calls=len(records),
        tools=dict(Counter(r["tool"] for r in records)),
        confirmed=sum(r["ok"] for r in records),
        components=dict(Counter(r["component"] for r in records if r["ok"])),
        employee_reviews=dict(Counter(e["review"]["decision"] for e in events if "review" in e)),
    )
