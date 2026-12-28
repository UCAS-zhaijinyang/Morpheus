"""Group permissions, revision and calendar index for Matrix and CalDAV."""

from .storage import encode
from .storage import require
from .storage import addresses
from .snapshot import _meta


class Collaboration:
    name = "Collaboration"

    def __init__(self, db, matrix=None, calendar=None):
        self.matrix, self.dav = matrix, calendar
        self.db = db
        db.executescript("""
            CREATE TABLE IF NOT EXISTS service_event(kind TEXT,local_id TEXT,remote_id TEXT,
                    PRIMARY KEY(kind,local_id));
            CREATE TABLE IF NOT EXISTS group_member(team TEXT,uid TEXT REFERENCES employee,
                    PRIMARY KEY(team,uid));
            CREATE TABLE IF NOT EXISTS chat(id INTEGER PRIMARY KEY,day INTEGER,
                    sender TEXT, destination TEXT, body TEXT);
            CREATE TABLE IF NOT EXISTS chat_seen(message INTEGER,uid TEXT,PRIMARY KEY(message,uid));
            CREATE TABLE IF NOT EXISTS shared_doc(team TEXT,title TEXT,revision INTEGER,
                    editor TEXT, body TEXT,PRIMARY KEY(team,title,revision));
            CREATE TABLE IF NOT EXISTS meeting(id INTEGER PRIMARY KEY,creator TEXT,team TEXT,
                    day INTEGER,minute INTEGER,duration INTEGER,topic TEXT);
        """)

    def _link(self, kind, key, event):
        require("error" not in event and event.get("event_id"), "missing service confirmation")
        remote = event["event_id"]
        self.db.execute("INSERT INTO service_event VALUES (?,?,?)", (kind, str(key), remote))
        return remote

    def _remote(self, kind, key):
        return self.db.execute(
            "SELECT remote_id FROM service_event WHERE kind=? AND local_id=?", (kind, str(key))
        ).fetchone()[0]

    def _verify(self, uid, destination, event, author, text):
        observation = self.matrix.read(uid, destination, event)
        require(
            observation["sender"] == author and observation["text"] == text,
            "Matrix receipt differs",
        )

    def members(self, team):
        return {
            row[0] for row in self.db.execute("SELECT uid FROM group_member WHERE team=?", (team,))
        }

    def groups(self, uid):
        return [
            row[0]
            for row in self.db.execute(
                "SELECT team FROM group_member WHERE uid=? ORDER BY team", (uid,)
            )
        ]

    def inbox(self, uid):
        return [
            dict(id=i, day=day, sender=sender, destination=target, text=body)
            for i, day, sender, target, body in self.db.execute(
                """SELECT * FROM chat WHERE sender<>? AND
                (destination=? OR destination IN (SELECT team FROM group_member WHERE uid=?))
                AND NOT EXISTS (SELECT 1 FROM handoff h JOIN case_record c USING(ref)
                    WHERE h.message=chat.id AND NOT EXISTS (
                        SELECT 1 FROM case_member m JOIN group_member g USING(uid,team)
                        WHERE m.ticket=c.ticket AND m.uid=h.recipient))
                AND NOT EXISTS (SELECT 1 FROM chat_seen WHERE message=chat.id AND uid=?) ORDER BY id""",
                (uid, uid, uid, uid),
            )
        ]

    def calendar(self, uid, day):
        return [
            dict(id=i, team=team, minute=start, duration=duration, topic=topic)
            for i, team, start, duration, topic in self.db.execute(
                """SELECT id,team,minute,duration,topic FROM meeting JOIN group_member USING(team)
                    WHERE uid=? AND day=? ORDER BY minute,id""",
                (uid, day),
            )
        ]

    def tools(self, uid):
        db = self.db

        def post_message(destination: str, text: str):
            """Send a private message to an employee ID or post to a group you belong to."""
            if destination not in addresses(db) and uid not in self.members(destination):
                return {"error": "Unknown recipient or no group access"}
            with db:
                mid = db.execute(
                    "INSERT INTO chat(day,sender,destination,body) VALUES (?,?,?,?)",
                    (_meta(db, "day"), uid, destination, text),
                ).lastrowid
                event = {}
                if self.matrix:
                    event["event_id"] = self._link(
                        "chat", mid, self.matrix.post(uid, destination, text)
                    )
            return dict(message=mid, sender=uid, destination=destination, **event)

        def read_messages():
            """Read only your own unseen direct and group messages."""
            rows = self.inbox(uid)
            if self.matrix:
                for r in rows:
                    r["event_id"] = self._remote("chat", r["id"])
                    self._verify(uid, r["destination"], r["event_id"], r["sender"], r["text"])
            with db:
                db.executemany("INSERT INTO chat_seen VALUES (?,?)", [(r["id"], uid) for r in rows])
            return {"messages": rows}

        def edit_document(team: str, title: str, base: str, body: str):
            """Write a group document against its current version. Use base 0 for a new title."""
            if uid not in self.members(team):
                return {"error": "No group access"}
            with db:
                v = db.execute(
                    """INSERT INTO shared_doc SELECT ?,?,coalesce(max(revision),0)+1,?,?
                    FROM shared_doc WHERE team=? AND title=? HAVING cast(coalesce(max(revision),0) AS TEXT)=?
                    RETURNING revision""",
                    (team, title, uid, body, team, title, base),
                ).fetchone()
                if not v:
                    return {"error": "Stale document base"}
                result = dict(team=team, title=title, revision=v[0], editor=uid)
                if self.matrix:
                    key = encode([team, title, v[0]])
                    result["event_id"] = self._link(
                        "doc", key, self.matrix.post(uid, team, encode(dict(result, body=body)))
                    )
            return result

        def read_document(team: str, title: str, revision: str):
            """Read a group document at an exact numeric revision or latest."""
            if uid not in self.members(team):
                return {"error": "No group access"}
            row = db.execute(
                """SELECT revision,editor,body FROM shared_doc WHERE team=? AND title=?
                   AND (?='latest' OR cast(revision as text)=?) ORDER BY revision DESC LIMIT 1""",
                (team, title, revision, revision),
            ).fetchone()
            if not row:
                return {"error": "No such document version"}
            result = dict(team=team, title=title, revision=row[0], editor=row[1], body=row[2])
            if self.matrix:
                event = self._remote("doc", encode([team, title, row[0]]))
                self._verify(uid, team, event, row[1], encode(result))
                result["event_id"] = event
            return result

        def book_meeting(team: str, day: str, minute: str, duration: str, topic: str):
            """Book a team meeting on a future workday. Times are minutes after midnight."""
            if not all(
                t.isascii() and t.isdigit() and len(t) <= 5 for t in (day, minute, duration)
            ):
                return {"error": "Invalid time"}
            d, start, length = map(int, (day, minute, duration))
            members = self.members(team)
            if uid not in members or not (
                _meta(db, "day") < d and length > 0 and 540 <= start < start + length <= 1020
            ):
                return {"error": "No team access or outside future work hours"}
            if any(
                x["minute"] < start + length and x["minute"] + x["duration"] > start
                for m in members
                for x in self.calendar(m, d)
            ):
                return {"error": "Calendar conflict"}
            with db:
                mid = db.execute(
                    "INSERT INTO meeting(creator,team,day,minute,duration,topic) VALUES (?,?,?,?,?,?)",
                    (uid, team, d, start, length, topic),
                ).lastrowid
                result = dict(meeting=mid, team=team, day=d, minute=start, duration=length)
                if self.dav:
                    result["event_id"] = self._link(
                        "meeting", mid, self.dav.book(uid, sorted(members), d, start, length, topic)
                    )
            return result

        def list_calendar(day: str):
            """Read your meetings for one workday number."""
            if not day.isascii() or not day.isdigit() or len(day) > 5:
                return {"error": "Invalid day"}
            rows = self.calendar(uid, int(day))
            if self.dav:
                for meeting in rows:
                    meeting["event_id"] = self._remote("meeting", meeting["id"])
                    actual = self.dav.read(uid, meeting["event_id"])
                    if (
                        not isinstance(actual, dict)
                        or "error" in actual
                        or not {"day", "minute", "duration", "topic"} <= actual.keys()
                    ):
                        return {"error": "Unconfirmed CalDAV read"}
                    require(
                        actual["day"] == int(day)
                        and all(actual[k] == meeting[k] for k in ("minute", "duration", "topic")),
                        "CalDAV receipt differs",
                    )
            return {"meetings": rows}

        return [
            post_message,
            read_messages,
            edit_document,
            read_document,
            book_meeting,
            list_calendar,
        ]
