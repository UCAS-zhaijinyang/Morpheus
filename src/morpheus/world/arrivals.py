"""Timed facts for ordinary projects. The clock publishes records, never employee tasks."""

from morpheus.simulation.storage import require, state


def validate(cfg, projects):
    growth = cfg["growth"]
    settings = cfg["simulation"]
    require(
        set(growth) == {"events"} and isinstance(growth["events"], list), "invalid growth profile"
    )
    seen = set()
    fields = {"project", "key", "source", "title", "body"}
    for row in growth["events"]:
        require(
            isinstance(row, dict)
            and set(row) == fields | {"day", "round"}
            and all(isinstance(row[k], str) and row[k].strip() for k in fields)
            and row["project"] in projects
            and type(row["day"]) is int
            and 1 <= row["day"] <= settings["days"]
            and type(row["round"]) is int
            and 1 <= row["round"] <= settings["rounds_per_day"],
            "invalid business publication",
        )
        slot = (row["project"], row["key"], row["day"], row["round"])
        require(slot not in seen, "duplicate business publication")
        seen.add(slot)


def _outside_fact(day):
    """One company's business calendar. Only sources outside the staff simulation speak here."""
    if day == 6:
        return (
            "release",
            "ac17-batch",
            "验收平台归档库",
            "AC-17 原批次环境索引",
            "批次 AC17-B02 在第 1 工作日 08:35（UTC+08）使用验收环境 UAT-B、"
            "镜像标签 report-uat:17、样本集 billing-02，默认账期配置为 2。"
            "N17 省略账期，H09、H10 各带原账期 1、2。原始批次未保存提交映射。"
            "本索引不含后续复测、合并或生产部署信息。",
        )
    if day == 7:
        return (
            "continuity",
            "gw31-ingress",
            "边缘接入归档",
            "GW-31 青屿两次请求的接入日志",
            "反馈所指工作日（UTC+08），接入日志将青屿会话 QY-310 的 F31 对应到"
            "16:02:11 的 E7，F32 对应到 16:07:53 的 E8。两条记录仅到接入层，"
            "均缺客户端收包时间。节点归属不能单独确认端到端中断。",
        )

    week, slot = divmod(day - 1, 5)
    tenant, concern = (
        ("锦川", "跨区域切换时的告警去重口径"),
        ("云浦", "企业网关路径监控的覆盖范围"),
        ("南麓", "连续超时与重复来单的统计口径"),
        ("星岸", "内网探针和客户端实际体验的区别"),
    )[(week - 1) % 4]
    case = f"CS-{100 + week}"
    if slot == 0:
        # An independent observation period. It says nothing about a customer's route.
        node = "E7" if week % 2 else "E8"
        missed = (3 * week + 1) % 7
        return (
            "continuity",
            "gateway-samples",
            "区域观测站",
            f"第 {day - 1} 工作日网关采样摘录",
            f"第 {day - 1} 工作日 15:00 至 16:00（UTC+08），华东节点 {node} 的 "
            f"60 次一分钟内网采样中有 {missed} 次未收到响应。"
            "归档未采集租户映射或客户端请求，不能换算为客户中断时长。",
        )
    if slot == 1:
        return None
    if slot == 2:
        return (
            "brief",
            f"question-{week}",
            "客户来信登记",
            f"{case} {tenant}网关服务咨询",
            f"{tenant}正在评估企业网关续约，希望了解{concern}，"
            f"并询问能否在第 {day + 3} 工作日前取得可对外使用的说明。客户尚未报告故障。",
        )
    if slot == 3:
        historical = 1 + (week - 1) % 2
        return (
            "release",
            f"billing-import-{week}",
            "账务接入登记",
            f"账单迁移批次 IM-{week} 的接口样本",
            f"第 {day} 工作日收到历史账单批次 IM-{week}，共 {32 + week * 7} 条。"
            f"源样本 H-{week} 的原账期为 {historical}，另附未指定账期的新报表 N-{week}。"
            "接入方询问两类输入的取值规则，以及能否沿用同一导入方式。"
            "仅含来源样本，尚无导入结果。",
        )
    return (
        "brief",
        f"question-{week}",
        "客户来信登记",
        f"{case} {tenant}补充咨询范围",
        f"{tenant}确认关心{concern}，仅涉及华东企业接入点，"
        f"希望在第 {day + 1} 工作日前获得适用于续约评估的说明。"
        "客户接受按区域汇总的示例，无需提供原始请求或其他租户信息。",
    )


def schedule(growth, days, *, ongoing_from=None):
    """Expand only through the requested horizon. Never change an archived company's config."""
    rows = [dict(r) for r in growth["events"] if r["day"] <= days]
    if ongoing_from is not None:
        require(type(ongoing_from) is int and ongoing_from > 0, "invalid calendar boundary")
        # Keep configured streams wholly separate, including their later revisions.
        configured = {(r["project"], r["key"]) for r in growth["events"]}
        for day in range(max(6, ongoing_from), days + 1):
            if fact := _outside_fact(day):
                team, key, source, title, body = fact
                key = "calendar/" + key
                if (team, key) not in configured:
                    rows.append(
                        dict(
                            day=day,
                            round=1,
                            project=team,
                            key=key,
                            source=source,
                            title=title,
                            body=body,
                        )
                    )
    return sorted(rows, key=lambda r: (r["day"], r["round"]))


def check_horizon(growth, days, rounds):
    if growth:
        require(
            all(r["round"] <= rounds for r in growth["events"] if r["day"] <= days),
            "selected rounds would skip a business publication",
        )


def install(db):
    db.execute("""CREATE TABLE business_publication(
        ref TEXT PRIMARY KEY REFERENCES material, day INTEGER NOT NULL, turn INTEGER NOT NULL,
        team TEXT NOT NULL REFERENCES project, stream TEXT NOT NULL, source TEXT NOT NULL,
        UNIQUE(team,stream,day,turn))""")


def advance(db, events, day, turn):
    require(day == state(db)["day"] and day > 0 and turn > 0, "invalid publication clock")
    with db:
        for row in events:
            if (row["day"], row["round"]) != (day, turn):
                continue
            publish(db, row, day, turn)


def publish(db, row, day, turn):
    team, key = row["project"], row["key"]
    previous = db.execute(
        """SELECT id,revision FROM business_publication JOIN material USING(ref)
           WHERE team=? AND stream=? ORDER BY revision DESC LIMIT 1""",
        (team, key),
    ).fetchone()
    if previous:
        rid, revision = previous[0], previous[1] + 1
    else:
        number = db.execute("SELECT count(DISTINCT id)+1 FROM material").fetchone()[0]
        rid, revision = f"R{number:09d}", 1
    ref = f"{rid}@{revision}"
    db.execute(
        """INSERT INTO material SELECT ?,?,?,lead,?,? FROM project WHERE team=?""",
        (ref, rid, revision, row["title"], row["body"], team),
    )
    db.execute("INSERT INTO library_scope VALUES (?,?)", (ref, team))
    db.execute("INSERT INTO reader SELECT uid,? FROM group_member WHERE team=?", (ref, team))
    db.execute(
        "INSERT INTO business_publication VALUES (?,?,?,?,?,?)",
        (ref, day, turn, team, key, row["source"]),
    )
    return ref


def notices(db, uid, day, turn):
    return [
        dict(ref=ref, title=title, source=source, project=project)
        for ref, title, source, project in db.execute(
            """SELECT ref,title,source,team FROM business_publication JOIN current_material USING(ref)
               WHERE employee=? AND day=? AND turn=? ORDER BY ref""",
            (uid, day, turn),
        )
    ]


def summary(db):
    count, distinct = db.execute(
        "SELECT count(*),count(DISTINCT id) FROM business_publication JOIN material USING(ref)"
    ).fetchone()
    return dict(published=count, streams=distinct, revisions=count - distinct)


def contacts(db):
    """Version contacts from successful assistant turns, including full-text search hits."""
    seen, revisited = set(), set()
    versions = {}
    for uid, ref, resource, revision in db.execute(
        """SELECT e.uid,p.ref,m.id,m.revision FROM business_publication p
           JOIN material m USING(ref) JOIN source_event e ON e.citation=p.ref
           WHERE e.kind='material' ORDER BY e.seq"""
    ):
        if (uid, ref) in seen:
            continue
        seen.add((uid, ref))
        key = uid, resource
        if key in versions and versions[key] < revision:
            revisited.add((uid, ref))
        versions[key] = min(revision, versions.get(key, revision))
    return dict(
        versions_seen=len({ref for _, ref in seen}),
        reader_versions=len(seen),
        after_earlier_version=len(revisited),
    )
