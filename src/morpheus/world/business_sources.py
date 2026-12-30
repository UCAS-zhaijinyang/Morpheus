"""Ordinary source records linked to the enterprise calendar, never to employee choices."""

from morpheus.simulation.snapshot import _meta
from morpheus.simulation.storage import require


# The service catalogue is independent of which tenant asks and when a question is revised.
_RULES = {
    "跨区域切换时的告警去重口径": (
        "GW-DP",
        "同一租户、服务和告警类型在首次触发起 5 分钟内重复告警合并计一次。"
        "满 5 分钟、恢复后重发或类型不同则另计。跨区切换不重置窗口。",
    ),
    "企业网关路径监控的覆盖范围": (
        "GW-PATH",
        "路径监控 2.4 覆盖华东企业入口 E7、E8 到区域网关的双向探测路径，按分钟采样。"
        "不含公网末端、客户内网及应用响应。版本覆盖不保证业务可用。",
    ),
    "连续超时与重复来单的统计口径": (
        "GW-COUNT",
        "同一租户、服务、路径连续三次一分钟探测超时记一次异常，首次恢复后重新计数。"
        "客户反馈另按租户、服务和发生时间戳去重，重复来单不累加中断时长。",
    ),
    "内网探针和客户端实际体验的区别": (
        "GW-SCOPE",
        "内网探针每分钟观测机房到网关的探测链路，不经过用户终端和公网接入。"
        "客户端体验核验须关联同一请求标识、路径与客户端收发时间，单凭内网采样无法判定。",
    ),
}


def _customer(row, day, people):
    case, _, label = row["title"].partition(" ")
    if not case.startswith("CS-") or not label.endswith(("网关服务咨询", "补充咨询范围")):
        return None
    tenant = label.removesuffix("网关服务咨询").removesuffix("补充咨询范围")
    topic = next((t for t in _RULES if t in row["body"]), None)
    if not topic or not tenant or not row["body"].startswith(tenant):
        return None
    code, rule = _RULES[topic]
    region = (
        "本次咨询已限定华东企业接入点。" if "华东企业接入点" in row["body"] else "来信未限定区域。"
    )
    return (
        f"{case} {tenant} {topic} · 制度、配置与授权原件",
        f"企业服务标准库联发原件，以下为本案适用的完整条文。{region}"
        f"{code} 第 3 版。{rule}"
        f"租户配置 {case}-E 第 2 版。{tenant}华东全部企业接入点适用上述规则，无例外或覆盖项。"
        f"制度与配置保管人 {people['platform']}，技术核验人 {people['monitoring']}，"
        f"披露范围审核职责由 {people['lead']} 承担。"
        f"授权 {case}-OUT 第 1 版。以上规则、配置与授权自第 {day} 工作日起至第 {day + 14} 工作日有效。"
        f"项目成员可直接查阅、核验并内部引用本文。企业常设披露制度仅授权向{tenant}说明上述华东"
        "规则、适用范围和限制，可附假设的区域汇总示例，仅供续约评估。"
        "不含原始请求、账号、其他租户或实际故障结论。超出范围须另行审批。",
    )


def _source(row, day, people, reporting):
    key, team = row["key"], row["project"]
    if team == "brief" and key.startswith("calendar/question-"):
        if row["source"] == "客户来信登记" and {"monitoring", "platform"} <= people.keys():
            return _customer(row, day, people)
    if (
        team == "brief"
        and key == "tenant-inquiry"
        and "GW-31 青屿" in row["title"]
        and "monitoring" in people
    ):
        return (
            "GW-31 青屿 · 服务说明披露范围",
            f"客户服务制度 GW-31 第 1 版。技术核验人 {people['monitoring']}，"
            f"范围审核负责人 {people['lead']}。青屿的部署版本可据该租户变更清单和租户配置归档"
            "按时段内部核验。常设权限仅允许向青屿披露已核实的分时段版本及监控边界，"
            "不包括原始日志、其他租户和未经确认的中断判断。",
        )
    if (
        team == "release"
        and "development" in people
        and (
            (key == "billing-acceptance" and row["title"].startswith("AC-17 "))
            or (key.startswith("calendar/billing-import-") and row["source"] == "账务接入登记")
        )
    ):
        batch = "AC-17" if key == "billing-acceptance" else "IM-" + key.rsplit("-", 1)[1]
        if batch not in row["title"]:
            return None
        return (
            "报表验收与账单迁移 · 账务接口与回归核验授权",
            f"账务接口 BILL 第 2 版。仓库保管人 {people['development']}，复核负责人 {people['lead']}。"
            f"未指定原账期的新报表按第 {reporting['current']} 期计算。"
            f"已入账记录须传入原账期，回归样本的原值为 {reporting['history']}。"
            "两类输入均经 service.py 的 statement_period 接口，省略原账期不等于保留历史值。"
            "项目中已有 Gitea 权限的成员可在 main 或指定完整提交上核验上述函数，"
            "结果以回归服务的逐项回执为准。授权不涵盖实际导入、生产部署或端到端验收。",
        )
    if (
        team == "continuity"
        and "monitoring" in people
        and (
            (key == "gateway-feedback" and "GW-31 青屿" in row["title"])
            or (key == "calendar/gateway-samples" and row["source"] == "区域观测站")
        )
    ):
        return (
            "网关观测 · 采样台账与事件关联规则",
            f"观测规约 GW-OBS 第 1 版。采样保管人 {people['monitoring']}，"
            f"事件复核负责人 {people['lead']}。项目成员获准内部核验本项目网关观测与脱敏归档。"
            "业务时区 UTC+08。逐分钟核验以逐节点原始探针为依据，未注明端点定义的"
            "区间摘要不支持推断边界分钟的状态。客户关联另需核对发生时的路由、"
            "请求标识及客户端收发记录。禁止将采样缺失换算为客户实际中断时长。",
        )


def schedule(db, calendar, first, days):
    """Use only the frozen directory and published calendar prefix, including on replay."""
    if first is None:
        return []
    require(type(first) is int and first >= 1, "invalid source start day")
    cfg = _meta(db, "normal_config")
    people = {team: {"lead": lead} for team, lead in db.execute("SELECT team,lead FROM project")}
    directory = cfg["organization"]["people"]
    for team, uid in db.execute("SELECT team,uid FROM group_member ORDER BY uid"):
        function = directory.get(uid, {}).get("function")
        if (
            function == "development"
            and not db.execute(
                "SELECT 1 FROM account WHERE uid=? AND service='Gitea'", (uid,)
            ).fetchone()
        ):
            continue
        if function:
            people[team].setdefault(function, uid)
    result, issued = {}, {}
    reserved = {(r["project"], r["key"]) for r in cfg["growth"]["events"]}
    for row in calendar:
        # Later rounds become eligible on the following morning. Only the latest version of
        # a source survives when several historical revisions become eligible on upgrade.
        day = max(first, row["day"] + int(row["round"] > 1))
        if day > days:
            continue
        team = row["project"]
        # Original operating rules remain applicable to future batches and observations.
        # Retain customer-specific terms through the fifteen-day consultation window.
        if (
            team == "brief"
            and row["key"].startswith("calendar/question-")
            and day - row["day"] >= 15
        ):
            continue
        key = "evidence/" + {
            "release": "billing-contract",
            "continuity": "gateway-observation",
        }.get(team, row["key"].removeprefix("calendar/"))
        scope = team, key
        if scope in reserved or (team != "brief" and scope in issued):
            continue
        record = _source(row, issued.get(scope, day), people[team], cfg["operations"]["reporting"])
        if not record:
            continue
        title, body = record
        issued.setdefault(scope, day)
        result[day, team, key] = dict(
            day=day,
            round=1,
            project=team,
            key=key,
            title=title,
            source="企业制度与配置原件库",
            body=body,
        )
    return sorted(result.values(), key=lambda r: r["day"])
