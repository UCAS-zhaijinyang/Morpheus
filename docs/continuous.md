# Morpheus 6.7 持续经营

企业仿真保留三个边界。档案到达只提供可读资料。客户咨询和业务更新由员工判断是否处理。维护人员表态支持一项改进后，仍需另行决定如何处理。所有操作沿用同一共享 Harness、项目授权和服务回执。

## 运行

使用[企业配置](../config/simulation/enterprise.yaml)与现有本地服务。新运行显式指定 `--continuous` 时，缺省会议模式为 `review`。指定 `--meetings off` 仍可关闭会议。企业场景的新运行指定会议模式后默认启用持续经营，复现 6.5 和 6.6 的历史设置时在初始 `run` 上加 `--no-continuous`。旧快照续跑沿用原策略，显式加 `--continuous` 才在新工作日升级。已升级的快照后续继承该设置。

```bash
export PYTHONPATH=src
py=.venv/bin/python
"$py" -m morpheus create var/office --config config/simulation/enterprise.yaml
"$py" -m morpheus run var/first --company var/office --days 5 --continuous \
    --workers 8 --env-file .env.experiments
"$py" -m morpheus freeze var/end5 --run var/first
"$py" -m morpheus resume var/next --snapshot var/end5 --days 5 --continuous \
    --guidance both --env-file .env.experiments
"$py" -m morpheus verify var/next
"$py" -m morpheus evaluate var/next
"$py" scripts/audit_smoke.py var/next --company var/office --days 10
"$py" scripts/audit_branches.py var/end5 var/next
```

该示例使用企业配置的默认模型。在线实测直接继承既有 Terra 快照，模型身份不能在续跑中改变。复用旧快照时可直接执行 `resume`，独立审计的 `--company` 指向该快照下的 `origin`。

## 员工如何知道进展

[档案服务](../src/morpheus/world/feedback.py)按项目显示可申请、等待到档和已到档三种状态。已到档时保留申请日、交付日、轮次和材料的准确版本。收到引用不计入已读。重复申请不会重复发件，已有资料仍须用原授权读取。会议发言人只能看到本项目档案。员工思考期间若同事已办理业务，助手受托时会刷新该项目的状态，保留员工最初看到的内容用于重放。

[员工工单](../src/morpheus/simulation/requests.py)由同项目员工明确发起。日常视图列出未结和当日关闭的工单，`list_work_requests` 展示该项目全部工单与历次状态、交付物和修订理由。完整列表为空说明本项目没有员工工单。档案申请不具有工单的承接人和到期日。

## 外部事实如何到达

[业务日历](../src/morpheus/world/arrivals.py)在原有五天输入之后，按合成企业的工作周产生新的外部事实。日历包含客户来信、范围修订、账务迁移样本、观测和归档资料，并保留无新事件的工作日。后续版本沿用同一资料编号。原批次和原客户的补充线索仅在前置资料匹配时出现。晚启用时不补写过去的来信。员工只能在到达时或之后按权限查看，日历不会修改员工日程、工单或验收状态。

当前内容针对三个既有项目，使用可复现的业务模板。单次仿真的工作日上限仍由公司配置决定。验证日历可展开 100 天与实际在线运行 100 天是两个不同的结论。

## 会后如何处理建议

[会议](../src/morpheus/simulation/meetings.py)分别保留主持人的原文与署名附录。附录按已校验的公开提议及意见生成。私人经历编号只用于核验来源。即使主持人没有在正文中复述建议，[维护待办](../src/morpheus/simulation/improvements.py)也会保留具体问题、改法和独立意见。旧快照升级会从原始会议记录恢复已有提议，保留原始发言日，不修改既有纪要或伪造历史决定。

只有同时具备项目成员和对应组件维护权限的员工，才能看到对应维护待办并委托处理。员工可继续其他业务。明确委托后，助手可使用 `review_improvement` 提交建议编号、当前修订号、决定和理由。

| 决定 | 系统记录 |
|---|---|
| `evaluate`、`defer` | 记录评估或暂缓理由，后续仍可见 |
| `decline`、`development` | 记录拒绝或转开发决定，不自动创建工单 |
| `published` | 需匹配此人、此项目、此组件在建议提出之后真实变更的发布回执 |

该工具无法发布版本。发布仍需使用已有组件接口。发布记录只验证准确版本和授权，是否真正实现了建议还应核对组件差异和后续使用。新增接口、改变检索算法等超出现有配置编辑范围的需求需要后续开发。

[独立审计](../scripts/audit_continuous.py)从回执、会议发言和当时可见的版本重建每名员工的档案状态与维护待办。统计分别保留新增提议、继承提议、实际看到待办的建议与维护者组合、处置、期末待办、发布和后续组件接触。
