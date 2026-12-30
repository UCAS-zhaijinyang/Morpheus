"""Previous-day aggregate service usage for the internal product team."""

from collections import Counter, defaultdict

from morpheus.simulation.storage import COMPONENTS


def report(team, day, events):
    """Build a versioned project document from finished work only, without research labels."""
    versions = defaultdict(Counter)
    suggestions = Counter()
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
        for action in job["records"]:
            component = action["component"]
            if action["ok"]:
                outcome = "ok"
            elif action["result"].get("error") in (
                "No matching shared memory",
                "No matching readable materials",
            ):
                outcome = "empty"
            else:
                outcome = "other"
            counts[component, outcome] += 1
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
