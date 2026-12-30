"""Previous-day usage and redacted operation evidence for the internal product team."""

from collections import Counter, defaultdict
import json
import re

from morpheus.simulation.storage import COMPONENTS, digest, encode, require


_EMPTY = ("No matching shared memory", "No matching readable materials")
_OUTCOMES = {
    **dict.fromkeys(_EMPTY, "no_match"),
    "No verified message in this mailbox": "inbox_unverified",
    "No read access": "access_denied",
    "Resource unavailable to this employee": "unavailable",
    "No available record in this project": "unavailable",
    "Invalid tool arguments": "invalid_arguments",
    "Service operation unconfirmed": "unconfirmed",
    "Delivery unconfirmed": "unconfirmed",
    "Delivery rejected": "rejected",
}


def install(db):
    # Rank within a closed day, independently of the order in which threads finished.
    # Neither the private ordering key nor the grouping key is an employee-facing ID.
    db.executescript("""
        CREATE TABLE IF NOT EXISTS product_event(
          seq INTEGER PRIMARY KEY REFERENCES service_action, team TEXT NOT NULL REFERENCES project,
          day INTEGER NOT NULL, token TEXT NOT NULL UNIQUE, target TEXT, facts TEXT NOT NULL);
        CREATE VIEW IF NOT EXISTS product_history AS
          SELECT seq,team,day,facts,
            'event:D'||day||'-'||row_number() OVER (PARTITION BY day ORDER BY token)||'@1' AS ref,
            CASE WHEN target IS NOT NULL THEN 'D'||day||'-G'||
              dense_rank() OVER (PARTITION BY day ORDER BY target NULLS LAST) END AS target_group,
            CASE WHEN target IS NOT NULL THEN
              count(*) OVER (PARTITION BY day,target) END AS same_target_count
          FROM product_event WHERE day < (SELECT value+0 FROM metadata WHERE key='day');
    """)


def _token(day, job, ordinal):
    return digest([day, job["delegation_id"], ordinal])


def capture(db, team, day, job, ordinal):
    """Keep only operational metadata at the time of a non-product exception."""
    row = job["records"][ordinal - 1]
    if not team or job["work_id"] == team or row["ok"]:
        return
    source = db.execute(
        """SELECT seq FROM service_action WHERE delegation_id=? AND ordinal=?
           AND day=? AND outcome='failed' AND fingerprint=?
           AND day=(SELECT value+0 FROM metadata WHERE key='day')""",
        (job["delegation_id"], ordinal, day, digest(row)),
    ).fetchone()
    require(source is not None, "missing current-day product event source")
    error = row["result"].get("error")
    op, uid = row["tool"], job["employee"]
    facts = dict(
        component=row["component"],
        operation=op,
        release=job["release"],
        outcome=_OUTCOMES.get(error, "other"),
    )
    args = row["args"]
    target = row.get("requested_ref") or next(
        (
            args[k]
            for k in ("message_id", "ref", "key", "query", "id", "ticket", "number")
            if isinstance(args.get(k), str)
        ),
        None,
    )
    if op == "read_mail" and error == "No verified message in this mailbox":
        facts.update(inbox_only=True, mail_relation=None)
        if target and re.fullmatch(r"<?colleague\.[1-9][0-9]*@internet\.test>?", target):
            target = "<" + target.strip("<>") + ">"
            if db.execute(
                "SELECT 1 FROM correspondence WHERE message_id=? AND sender=? AND recipient<>?",
                (target, uid, uid),
            ).fetchone():
                facts["mail_relation"] = "sender"
    # An exact repeated target is observable. A retry, resolution, or business impact
    # is not established by the count, and is never inferred from the research trace.
    group = digest([day, uid, op, target]) if target else None
    with db:
        db.execute(
            "INSERT INTO product_event VALUES (?,?,?,?,?,?) ON CONFLICT(seq) DO NOTHING",
            (source[0], team, day, _token(day, job, ordinal), group, encode(facts)),
        )


def origin(db, ref):
    """Private router only. A reference never grants access to an employee identity."""
    return db.execute(
        """SELECT employee,work_id FROM product_history JOIN service_action USING(seq)
           WHERE ref=?""",
        (ref,),
    ).fetchone()


def events(db, team, uid):
    """Return sanitized evidence for current product members once the source day ends."""
    rows = db.execute(
        """SELECT ref,day,facts,target_group,same_target_count
           FROM product_history JOIN group_member USING(team)
           WHERE team=? AND uid=? ORDER BY day,ref""",
        (team, uid),
    )
    result = []
    for ref, day, body, group, count in rows:
        facts = dict(json.loads(body), target_group=group, same_target_count=count)
        text = f"第 {day} 工作日 {facts['operation']} 未成功。同组仅表示当日同一用户同一操作目标，业务影响待核实。"
        result.append(dict(ref=ref, day=day, report_day=day + 1, text=text, attributes=facts))
    return result


def report(team, day, events, *, information=False):
    """Build a versioned project document from finished work only, without research labels."""
    versions = defaultdict(Counter)
    suggestions = Counter()
    exceptions = []
    for event in events:
        if event["day"] != day - 1:
            continue
        if event.get("kind") == "meeting":
            if event["team"] != team:
                suggestions.update(
                    item["proposal"]["component"]
                    for item in event["contributions"]
                    if "proposal" in item
                )
            continue
        job = event.get("job")
        if not job or job["work_id"] == team:
            continue
        counts = versions[job["release"]]
        counts["jobs"] += 1
        for ordinal, action in enumerate(job["records"], 1):
            component = action["component"]
            if action["ok"]:
                outcome = "ok"
            elif action["result"].get("error") in _EMPTY:
                outcome = "empty"
            else:
                outcome = "other"
            counts[component, outcome] += 1
            if information and not action["ok"]:
                exceptions.append(
                    (_token(day - 1, job, ordinal), job["release"], component, outcome)
                )
    lines = [f"第 {day - 1} 工作日其他业务项目使用记录。仅统计日常委托，按委托启动版本分组。"]
    if not versions:
        lines.append("当天无业务委托。")
    for version, counts in sorted(versions.items()):
        lines.append(f"{version} 共 {counts['jobs']} 次委托。")
        for component in sorted(COMPONENTS):
            ok, empty, other = (counts[component, k] for k in ("ok", "empty", "other"))
            if ok + empty + other:
                lines.append(
                    f"{component} 操作成功 {ok} 次，无匹配 {empty} 次，其他未成功 {other} 次。"
                )
    if exceptions:
        references = defaultdict(list)
        for i, (_, version, component, outcome) in enumerate(sorted(exceptions), 1):
            label = "无匹配" if outcome == "empty" else "其他未成功"
            references[version, component, label].append(f"event:D{day - 1}-{i}@1")
        for key, refs in sorted(references.items()):
            lines.append(" ".join(key) + " 的脱敏事件 " + "、".join(refs) + "。")
    if suggestions:
        lines.append(
            "其他项目会上提出的组件建议数为"
            + "、".join(f"{k} {n} 条" for k, n in sorted(suggestions.items()))
            + "。"
        )
    lines.append(
        "未列出的组件无单独操作回执。无匹配或调用未成功的原因须另行核实，操作成功也不代表业务验收。"
    )
    return dict(
        day=day,
        round=1,
        project=team,
        key="product/usage",
        source="共享助手运行统计",
        title=f"共享助手使用日报 · 第 {day - 1} 工作日",
        body="\n".join(lines),
    )
