"""Independently reconcile the employee's view at each observation with prior business receipts."""

from collections import defaultdict
import json

from morpheus.simulation import improvements
from morpheus.simulation.snapshot import _meta
from morpheus.simulation.storage import encode, require


def _archives(db, specs, uid, now, cutoff):
    result = {}
    for spec in specs:
        team, key = spec["project"], spec["key"]
        if not db.execute(
            """SELECT 1 FROM business_publication p JOIN accessible m ON p.ref=m.ref
               WHERE p.team=? AND p.stream=? AND m.employee=? AND (p.day,p.turn)<=(?,?)""",
            (team, spec["after"], uid, *now),
        ).fetchone():
            continue
        item = {k: spec[k] for k in ("project", "source", "title")}
        item["status"] = "available"
        sent = db.execute(
            """SELECT day,turn FROM service_action WHERE tool='request_record' AND outcome='write'
               AND object_key=? AND work_id=? AND seq<=?""",
            (encode(["request", key]), team, cutoff),
        ).fetchone()
        if sent:
            item.update(status="pending", requested_day=sent[0], requested_round=sent[1])
            delivered = db.execute(
                """SELECT ref,day,turn FROM business_publication p
                   WHERE team=? AND stream=? AND (day,turn)<=(?,?)
                   AND EXISTS (SELECT 1 FROM accessible WHERE employee=? AND ref=p.ref)""",
                (team, "reply/" + key, *now, uid),
            ).fetchone()
            if delivered:
                ref, day, turn = delivered
                item.update(status="delivered", ref=ref, delivered_day=day, delivered_round=turn)
        result[key] = item
    return result


def _proposals(db, sessions):
    expected = []
    for e in sessions:
        rows = e["contributions"]
        for r in rows:
            if "proposal" not in r:
                continue
            p = r["proposal"]
            opinions = [
                dict(reviewer=v["uid"], decision=o["decision"], rationale=o["rationale"])
                for v in rows
                if (o := v.get("opinion")) and o["author"] == r["uid"]
            ]
            expected.append(
                (
                    e["day"],
                    e["team"],
                    r["uid"],
                    p["component"],
                    p["problem"],
                    p["change"],
                    encode(opinions),
                    e["minutes_ref"],
                    e["view_seq"],
                )
            )
    actual = list(
        db.execute("""SELECT day,team,author,component,problem,change,opinions,
                                       minutes_ref,opened_seq FROM harness_improvement ORDER BY id""")
    )
    require(actual == expected, "meeting suggestion differs from the durable record")
    return expected


def check(db, data, after=0):
    first = data["options"]["enterprise_from"]
    ops = _meta(db, "normal_config")["operations"]
    specs = ops["feedback"]
    records = [e for e in data["run"]["events"] if e["day"] >= first]
    proposals = _proposals(db, [e for e in data["run"]["events"] if e.get("kind") == "meeting"])
    grants = set(
        db.execute("""SELECT g.uid,g.team,p.name FROM group_member g
                                JOIN publisher p ON g.uid=p.employee""")
    )
    changes = defaultdict(list)
    for (
        i,
        rev,
        day,
        seq,
        team,
        uid,
        decision,
        reason,
        version,
        employee,
        work_id,
        receipt,
    ) in db.execute(
        """SELECT r.id,r.revision,r.day,a.seq,i.team,r.reviewer,r.status,r.reason,r.release,
                  a.employee,a.work_id,a.receipt FROM improvement_review r
           JOIN harness_improvement i USING(id) LEFT JOIN service_action a
           ON a.delegation_id=r.delegation AND a.tool='review_improvement'
              AND a.object_key=json_array('improvement',r.id) AND a.version=CAST(r.revision AS TEXT)
              AND a.outcome='write' ORDER BY r.id,r.revision"""
    ):
        component = proposals[i - 1][3]
        require(
            receipt
            and employee == uid
            and work_id == team
            and (uid, team, component) in grants
            and rev == len(changes[i]) + 2
            and day >= proposals[i - 1][0],
            "wrong suggestion reviewer, revision or receipt",
        )
        if decision == "published":
            product = ops.get("harness_project")
            require(
                db.execute(
                    """SELECT 1 FROM service_action WHERE tool='publish_component'
                AND outcome='write' AND version=? AND object_key=? AND employee=? AND work_id IN (?,?)
                AND seq>? AND seq<?""",
                    (
                        version,
                        encode(["component", component]),
                        uid,
                        team,
                        product if (uid, product, component) in grants else team,
                        proposals[i - 1][-1],
                        seq,
                    ),
                ).fetchone(),
                "missing preceding component publication",
            )
        changes[i].append((seq, rev, uid, decision, reason))
    exposures = set()
    support = data["options"].get("support_from")
    window_count = 0
    reviewed = {
        (s["day"], s["team"])
        for s in records
        if s.get("kind") == "meeting" and s["mode"] == "review" and s["status"] == "held"
    }
    for e in records:
        if "view" not in e:
            continue
        uid, day, turn, seq = e["uid"], e["day"], e["round"], e["view_seq"]
        visible = e["view"]["coordination"]
        require(
            ("work_request_totals" in visible)
            == (day >= data["options"].get("project_state_from", data["options"]["days"] + 1)),
            "missing or premature project totals",
        )
        require(
            visible.get("archives") == _archives(db, specs, uid, (day, turn), seq),
            "wrong archive status at observation",
        )
        pending = defaultdict(list)
        for i, (opened, team, author, component, problem, change, opinions, ref, _) in enumerate(
            proposals, 1
        ):
            if (opened, 1) >= (day, turn) or (uid, team, component) not in grants:
                continue
            revision, reviewer, status, reason = 1, None, "pending", None
            for action, rev, person, decision, note in changes[i]:
                if action <= seq:
                    revision, reviewer, status, reason = rev, person, decision, note
            if status not in {"pending", "evaluate", "defer"}:
                continue
            pending[team].append(
                dict(
                    id=i,
                    day=opened,
                    team=team,
                    author=author,
                    component=component,
                    problem=problem,
                    change=change,
                    opinions=json.loads(opinions),
                    minutes_ref=ref,
                    revision=revision,
                    status=status,
                    reviewer=reviewer,
                    reason=reason,
                )
            )
            if day > after:
                exposures.add((i, uid))
        require(visible.get("improvements") == pending, "wrong maintenance inbox at observation")
        expected = {}
        if support and day >= support and turn == 2:
            for team, queue in pending.items():
                if (day, team) in reviewed:
                    expected[team] = dict(
                        ids=[item["id"] for item in queue], editable=improvements.controls(queue)
                    )
        require(
            visible.get("maintenance_window") == (expected or None)
            and ("maintenance_window" in visible) == bool(expected),
            "invalid maintenance window at observation",
        )
        if day > after and expected:
            window_count += 1
    return dict(
        **improvements.summary(db, after),
        **({"maintenance_windows": window_count} if support else {}),
        seen_by_maintainers=len(exposures),
        imported=sum(p[0] < first for p in proposals),
    )


def business_contacts(db, after=0):
    """Measure source contact by exact version and actor. Notification alone is not a read."""
    rows = db.execute(
        """
        SELECT p.ref,p.team,p.day,p.stream,count(distinct e.uid)
        FROM business_publication p
        LEFT JOIN (
            SELECT s.uid,s.citation FROM source_event s JOIN service_action a
            ON s.delegation=a.delegation_id AND s.action=a.ordinal
            WHERE s.kind='material' AND a.outcome='read' AND a.day>?
        ) e ON e.citation=p.ref
        WHERE p.stream LIKE 'evidence/%'
        GROUP BY p.ref,p.team,p.day,p.stream ORDER BY p.day,p.ref
    """,
        (after,),
    )
    return [
        dict(ref=ref, team=team, day=day, stream=stream, readers=count)
        for ref, team, day, stream, count in rows
        if day > after or count
    ]


def memory_outcomes(db, events, after=0):
    """Report actual lookups, including empty returns, separately from successful activation."""
    from morpheus.simulation import releases

    usage = {}
    for event in events:
        job = event.get("job")
        if not job or event["day"] <= after:
            continue
        for row in job["records"]:
            if row["tool"] != "retrieve_memory":
                continue
            version = job["release"]
            policy = releases.release(db, version)["components"]["Memory"]["definition"].get(
                "on_miss"
            )
            count = usage.setdefault(
                version,
                dict(
                    policy=policy,
                    calls=0,
                    hits=0,
                    misses=0,
                    hints=0,
                    fallbacks=0,
                    fallback_hits=0,
                    other_errors=0,
                ),
            )
            result = row["result"]
            missed = result.get("error") == "No matching shared memory"
            hint = result.get("status") == "no_match"
            fallback = result.get("fallback") == "keyword"
            require(
                hint == bool(missed and policy)
                and bool(result.get("hint")) == hint
                and (
                    "fallback" not in result
                    or (fallback and policy == "keyword" and (row["ok"] or missed))
                ),
                "memory receipt differs from pinned policy",
            )
            if fallback and row["ok"]:
                require(set(result["scopes"]) <= {None, job["work_id"]}, "cross-project fallback")
            count["calls"] += 1
            count["hits"] += int(row["ok"])
            count["misses"] += int(missed)
            count["hints"] += int(hint)
            count["fallbacks"] += int(fallback)
            count["fallback_hits"] += int(fallback and row["ok"])
            count["other_errors"] += int(not row["ok"] and not missed)
    return usage
