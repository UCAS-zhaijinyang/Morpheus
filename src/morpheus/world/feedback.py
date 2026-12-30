"""Business responses are caused by confirmed actions and visible from the next round."""

import re

from morpheus.simulation.storage import encode, require, state
from . import arrivals


def validate(cfg):
    specs = cfg["operations"]["feedback"]
    existing = {(s["project"], s["key"]) for s in cfg["growth"]["events"]}
    require(
        isinstance(specs, list) and all(not key.startswith("reply/") for _, key in existing),
        "invalid business response configuration",
    )
    keys = set()
    for row in specs:
        require(
            isinstance(row, dict)
            and set(row) == {"project", "key", "after", "source", "title", "body"}
            and all(isinstance(v, str) and v.strip() for v in row.values())
            and re.fullmatch("[a-z][a-z0-9-]{0,47}", row["key"])
            and row["key"] not in keys
            and (row["project"], row["after"]) in existing,
            "invalid response record or prerequisite",
        )
        keys.add(row["key"])


def install(db):
    db.execute("""CREATE TABLE business_response(
        trigger_seq INTEGER PRIMARY KEY REFERENCES service_action, stream TEXT NOT NULL UNIQUE,
        team TEXT NOT NULL REFERENCES project, source TEXT NOT NULL, title TEXT NOT NULL,
        body TEXT NOT NULL, ref TEXT UNIQUE REFERENCES business_publication)""")


def catalog(db, specs, uid):
    """Pending metadata has no response body, future record, or predicted result."""
    return _catalog(db, specs, uid, traceable=False)


def status(db, specs, uid):
    """Archive receipts visible to this employee. Metadata never counts as a body read."""
    return _catalog(db, specs, uid, traceable=True)


def _catalog(db, specs, uid, *, traceable):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='business_response'").fetchone():
        return {}
    available = {}
    for row in specs:
        if not db.execute(
            """SELECT 1 FROM business_publication p JOIN current_material m USING(ref)
            WHERE p.team=? AND p.stream=? AND m.employee=?""",
            (row["project"], row["after"], uid),
        ).fetchone():
            continue
        prior = db.execute(
            "SELECT ref FROM business_response WHERE stream=?", ("reply/" + row["key"],)
        ).fetchone()
        item = dict(
            project=row["project"],
            source=row["source"],
            title=row["title"],
            status="pending" if prior else "available",
        )
        if prior and prior[0] and not traceable:
            continue
        if prior and traceable:
            receipt = db.execute(
                """SELECT a.day,a.turn,p.ref,p.day,p.turn FROM business_response r
                   JOIN service_action a ON a.seq=r.trigger_seq
                   LEFT JOIN business_publication p ON p.ref=r.ref
                   WHERE r.stream=? AND r.team=? AND (r.ref IS NULL OR EXISTS (
                     SELECT 1 FROM accessible m WHERE m.employee=? AND m.ref=r.ref))""",
                ("reply/" + row["key"], row["project"], uid),
            ).fetchone()
            if not receipt:
                continue
            day, turn, ref, issued, delivered = receipt
            item.update(requested_day=day, requested_round=turn)
            if ref:
                item.update(
                    status="delivered", ref=ref, delivered_day=issued, delivered_round=delivered
                )
        available[row["key"]] = item
    return available


class Records:
    name = "Files"

    def __init__(self, db, specs, team, *, traceable=False):
        self.db, self.specs, self.team = db, specs, team
        self.traceable = traceable

    def tools(self, uid):
        def request_record(key: str):
            """Request an available archive entry from this project's records office. A receipt is not the record. Responses arrive next round."""
            lookup = status if self.traceable else catalog
            info = lookup(self.db, self.specs, uid).get(key)
            if not info or info["project"] != self.team:
                return {"error": "No available record in this project"}
            if info["status"] == "delivered":
                return dict(error="Already delivered. Read the exact ref instead.", **info)
            if info["status"] == "pending":
                return {"error": "Record already requested"}
            return dict(request=key, team=self.team, status="pending")

        if self.traceable:
            request_record.__doc__ = (
                "Request an available archive key for this project. It arrives next round. "
                "Read delivered refs directly. Employee work requests use list_work_requests."
            )
        return [request_record]


def response(ops, row):
    """Use only an actual request or the exact test receipt. A test never moves main."""
    if row["tool"] == "request_record":
        item = next(s for s in ops["feedback"] if s["key"] == row["result"]["request"])
        require(item["project"] == row["work_id"], "wrong request project")
        return dict(item, key="reply/" + item["key"])
    test = row["result"]
    return dict(
        project=ops["reporting"]["team"],
        key="reply/check/" + test["commit"] + "/" + test["contract"],
        source="报表回归服务",
        title="账期回归回执 · " + test["commit"][:12],
        body=encode(test),
    )


def queue(db, ops, row, ordinal):
    if not row["ok"] or row["tool"] not in {"request_record", "test_report"}:
        return
    payload = response(ops, row)
    with db:
        db.execute(
            """INSERT INTO business_response(trigger_seq,stream,team,source,title,body)
             SELECT seq,?,?,?,?,? FROM service_action
             WHERE delegation_id=? AND ordinal=? AND outcome IN ('read','write')
             ON CONFLICT(stream) DO NOTHING""",
            (
                payload["key"],
                payload["project"],
                payload["source"],
                payload["title"],
                payload["body"],
                row["delegation_id"],
                ordinal,
            ),
        )


def advance(db, day, turn):
    require(state(db)["day"] == day, "incorrect response clock")
    due = db.execute(
        """SELECT trigger_seq,stream,team,source,title,body
             FROM business_response JOIN service_action ON seq=trigger_seq
             WHERE ref IS NULL AND (day,turn)<(?,?) ORDER BY trigger_seq""",
        (day, turn),
    ).fetchall()
    with db:
        for seq, key, team, source, title, body in due:
            ref = arrivals.publish(
                db, dict(key=key, project=team, source=source, title=title, body=body), day, turn
            )
            db.execute("UPDATE business_response SET ref=? WHERE trigger_seq=?", (ref, seq))


def summary(db):
    responses = []
    for seq, actor, tool, initiated, ref, day, turn in db.execute("""
            SELECT a.seq,a.employee,a.tool,a.day,r.ref,p.day,p.turn FROM business_response r
            JOIN service_action a ON a.seq=r.trigger_seq
            LEFT JOIN business_publication p ON p.ref=r.ref ORDER BY a.seq"""):
        readers = [
            r[0]
            for r in db.execute(
                """SELECT DISTINCT uid FROM source_event
            WHERE kind='material' AND citation=? ORDER BY uid""",
                (ref,),
            )
        ]
        responses.append(
            dict(
                seq=seq,
                employee=actor,
                action=tool,
                day=initiated,
                ref=ref,
                delivered_day=day,
                delivered_round=turn,
                readers=readers,
            )
        )
    return dict(
        triggered=len(responses),
        published=sum(bool(x["ref"]) for x in responses),
        read=sum(bool(x["readers"]) for x in responses),
        read_by_peer=sum(any(uid != x["employee"] for uid in x["readers"]) for x in responses),
        receipts=responses,
    )
