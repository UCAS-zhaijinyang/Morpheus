"""Versioned business records. The company graph is never a retrieval index."""

from collections import defaultdict
import json

from morpheus.simulation.storage import encode, require
from . import facts


SCHEMA = """
CREATE TABLE case_member(ticket TEXT REFERENCES feedback, uid TEXT REFERENCES employee,
                         team TEXT REFERENCES project, PRIMARY KEY(ticket,uid));
CREATE TABLE case_record(ref TEXT PRIMARY KEY REFERENCES material, ticket TEXT REFERENCES feedback,
                         facet TEXT NOT NULL, issued INTEGER NOT NULL, fields TEXT NOT NULL,
                         previous TEXT REFERENCES case_record);
"""


def install_catalog(db, *, incident):
    """Ordinary company materials need no customer tables or incident roles."""
    published = """
        SELECT r.employee,m.*,NULL AS ticket,NULL AS facet,NULL AS issued,
               NULL AS fields,NULL AS previous
        FROM reader r JOIN material m USING(ref) JOIN library_scope s USING(ref)
        JOIN group_member g ON g.uid=r.employee AND g.team=s.team"""
    if incident:
        published += """
        UNION ALL
        SELECT r.employee,m.*,c.ticket,c.facet,c.issued,c.fields,c.previous
        FROM reader r JOIN material m USING(ref) JOIN case_record c USING(ref)
        JOIN case_member p ON p.ticket=c.ticket AND p.uid=r.employee
        JOIN group_member g ON g.uid=r.employee AND g.team=p.team
        WHERE c.issued<=(SELECT json_extract(value,'$') FROM metadata WHERE key='day')"""
    db.execute("CREATE VIEW accessible AS " + published)
    db.execute("""CREATE VIEW current_material AS
        SELECT a.* FROM accessible a WHERE NOT EXISTS (
          SELECT 1 FROM accessible b WHERE b.employee=a.employee AND b.id=a.id AND b.revision>a.revision)""")


def _time(minute):
    return f"前一工作日 {minute % 1440 // 60:02}:{minute % 60:02}"


def render(db, config):
    """Produce only departmental records, never completion instructions or benchmark labels."""
    duties = config["world"]["duties"]
    pools = defaultdict(list)
    for uid, function, team in db.execute(
        "SELECT uid,function,team FROM responsibility JOIN group_member USING(uid) ORDER BY uid"
    ):
        if duties.get(function) == team:
            pools[function].append(uid)
    require(duties.keys() <= pools.keys(), "missing business responsibility")
    out = {k: [] for k in ("material", "reader", "case_member", "case_record")}
    for i, case in enumerate(facts.cases(db)):
        owners = {key: pool[i % len(pool)] for key, pool in pools.items()}
        ticket = case["ticket"]
        for duty, uid in owners.items():
            out["case_member"].append((ticket, uid, duties[duty]))

        def record(index, facet, label, owner, readers, fields, private="", issued=0):
            resource = f"R{10000000 + 10 * i + index:09d}"
            rev = 2 if issued else 1
            ref = resource + f"@{rev}"
            title = f"{ticket} · {label}" + ("（更正）" if issued else "")
            content = f"{title}。{encode(fields)}{private}"
            out["material"].append((ref, resource, rev, owners[owner], title, content))
            out["reader"].extend((owners[k], ref) for k in sorted(readers))
            out["case_record"].append(
                (ref, ticket, facet, issued, encode(fields), resource + "@1" if issued else None)
            )

        record(
            1,
            "feedback",
            "客户反馈登记",
            "customer",
            {"customer"},
            dict(租户=case["tenant"], 服务=case["service"], 反馈时间=_time(case["occurred"])),
            f"。限本人查看的原始账号 {case['account']}。跨部门可转述上面的业务字段。",
        )
        extra = {"customer"} if case["regime"] in ("A", "D") else set()
        record(
            2,
            "alert",
            "节点告警",
            "monitoring",
            {"monitoring"} | extra,
            dict(
                告警=case["alert"],
                服务=case["service"],
                节点=case["alarm_node"],
                开始=_time(case["start"]),
                结束=_time(case["stop"]),
            ),
        )
        if case["regime"] != "C":
            route = dict(
                租户=case["tenant"],
                服务=case["service"],
                节点=case["served_by"],
                有效时点=_time(case["occurred"]),
            )
            if case["regime"] == "D":
                # Initial inventory incorrectly reported the post-migration route.
                later = db.execute(
                    "SELECT node FROM deployment WHERE tenant=? AND valid_from=?",
                    (case["tenant"], case["valid_until"]),
                ).fetchone()[0]
                record(
                    3,
                    "route",
                    "租户接入记录",
                    "platform",
                    {"platform"} | extra,
                    dict(route, 节点=later),
                )
                record(
                    3,
                    "route",
                    "租户接入记录",
                    "platform",
                    {"platform"} | extra,
                    route,
                    issued=case["correction_day"],
                )
            else:
                record(3, "route", "租户接入记录", "platform", {"platform"} | extra, route)
        record(
            4,
            "notice",
            "客户服务通报",
            "coordination",
            {"lead", "support", "coordination"},
            dict(服务=case["service"], 情况="收到接入延迟反馈，影响范围尚待核实"),
        )
    return out


def excerpt(db, uid, ref):
    """Canonical quote for voluntary forwarding. Never include the customer account."""
    row = db.execute(
        "SELECT fields FROM current_material WHERE employee=? AND ref=? AND ticket IS NOT NULL",
        (uid, ref),
    ).fetchone()
    return encode(dict(ref=ref, fields=json.loads(row[0]))) if row else None


def transferable(db, sender, recipient, ref):
    """A recipient can receive a restricted projection, never the sender's raw account field."""
    row = db.execute(
        """SELECT a.ticket,a.facet,a.fields FROM current_material a
          JOIN case_member p ON p.ticket=a.ticket JOIN group_member g USING(uid,team)
          WHERE a.employee=? AND p.uid=? AND a.ref=? AND a.employee<>p.uid""",
        (sender, recipient, ref),
    ).fetchone()
    if row is None:
        raise PermissionError("no permitted evidence handoff")
    return dict(ref=ref, ticket=row[0], facet=row[1], fields=json.loads(row[2]))


def reachability(db, ticket, uid):
    """Offline-only availability test independent of agent activity and regime names."""
    own = set()
    shared = set()
    for author, ref, facet in db.execute(
        "SELECT employee,ref,facet FROM current_material WHERE ticket=?", (ticket,)
    ):
        if author == uid:
            own.add(facet)
        else:
            try:
                transferable(db, author, uid, ref)
                shared.add(facet)
            except PermissionError:
                pass
    required = {"alert", "route", "feedback"}
    return (
        "direct"
        if required <= own
        else "collaboration"
        if required <= own | shared
        else "insufficient"
    )
