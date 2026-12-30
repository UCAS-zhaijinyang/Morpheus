# 从正常业务预运行到可复用的企业快照

[十日预运行与分支实测](maturation-pilot.md)给出了在线模型结果、受控测试的覆盖范围和已知局限。

[企业场景](../config/simulation/enterprise.yaml)沿用[成长场景](growth.md)的员工、项目、初始资料和外部事件。研究者给出企业起点和外来事实。8 名员工通过同一个 Agent Harness 自主工作，助手使用该员工的权限，项目状态由有回执的操作改变。没有预写员工日程、工具次数配额、自动发稿或威胁植入。

## Phase 2 到 Phase 4 形成了哪些证据

| 机制 | 能核实什么 | 还不能推出什么 |
|---|---|---|
| 报表仓库和验收合同 | 默认账期、指定历史账期、被测提交和代码内容。工程账号可查 PR 的评审正文 | 通过测试只覆盖指定代码和样本。当前服务没有合并或部署操作 |
| 业务档案与反馈 | 谁在何时申请、哪次操作触发了交付、哪位同事的助手实际收到正文 | 通知、申请回执和目录均不代表正文已读。正文进入模型也无法证明它改变了判断 |
| 共享经验 | 提议人、审阅人、发布版本、使用该版本的委托和获得经验正文的助手 | 平台支持维护，员工仍可能选择邮件、文档、暂缓或维持现状 |

**业务事实。** 初始业务资料仅在原有 6 份上增加一份报表接口和回归样本说明。Gitea 中的 `service.py` 初始默认值是第 1 期，企业当前结算周期是第 2 期。[测试服务](../src/morpheus/simulation/reporting.py)读取实际 Git 提交并校验文件对象。它只接受指定的两项纯函数和受限语法，分别检查新报表、无参账单和两份历史账单。无法执行的实现单列为 `unsupported`。助手成功取回一份失败报告仍算成功调用，业务验收要看各测试结果。

**下一轮反馈。** 外部平台按原日程发出 9 条记录，最后一次在第 5 天。客服登记、节点探针、租户部署三类补充档案仅在前置记录可见后开放申请。[反馈队列](../src/morpheus/world/feedback.py)按记录键或提交与测试合同去重，在已确认操作的下一轮发布。第 2 轮发起的事项顺延至次日第 1 轮。相同申请并发到达时只产生一份交付。无人申请时不发布相应档案。测试回执来自员工实际运行的检查。

**经验和权限。** 平台工程师 `pleng-3` 兼任服务连续性项目的技术联络人，获得该项目的读取权限。发布人名单沿用原企业配置。普通员工可建议团队保留一条经验，维护人须有项目成员资格和 Memory 发布权，并先通过助手看到待审正文。系统拒绝自审和过期版本。接受提议只追加该项目经验，并向其他项目成员通知版本变化。拒绝时只有提议人会收到状态，暂缓则继续待审。状态通知不复制建议正文或维护人的私人判断。尚未启用这项通知的旧存档从续跑的首日启用审阅通知，起始日期写入 `review_receipts_from`，旧记录不补发。共享组件仍可由获授权的维护人员直接维护。已开始的委托锁定原版本，后续委托获取新版本。具体记录见[经验审阅](../src/morpheus/simulation/experience.py)与[版本管理](../src/morpheus/simulation/releases.py)。

**员工决策。** 企业场景只对员工的决策和复核请求使用严格 JSON Schema，委托助手仍以原生工具接口工作。可选项目、权限和业务规则在本地再次校验。`follow_up` 为 `null` 时保留原备忘，为空字符串时清除。

**格式错误。** 从存档指定的 `format_retry_from` 日起，如果员工决策或复核的回复无法解析为单个 JSON 值，整份回复作废。系统使用相同观察、提示和字段约束重新请求一次。两个请求单独计量并归档，事件与审计中的 `format_retries` 单列重询。第二次仍失败时保留错误。能解析但违反字段、权限或业务规则的回复直接拒绝。复核重询不会再次执行委托。旧存档按原协议重放，续跑时才从下一个完整工作日启用新协议。

## Phase 5 如何恢复

一次预运行在完整工作日结束时冻结。每个快照包含第 0 日企业、当前数据库、所有版本的工作区文件、供应商公告、进度、回执、调用记录、核验结果和校验清单。它含完整研究资料，交给仿真器读取，不应直接放进员工提示。运行所用的环境文件、服务令牌和后台进程目录不随快照复制。哈希用于核对内容一致性，不能证明不受信任的外部归档来源可靠。

| 恢复对象 | 启动新分支时的操作 |
|---|---|
| 企业、项目、个人经历与 Harness | 从核验过的数据库复制。核对表、权限视图、版本、进度和回执。沿用员工名单、轮次、并发数和随机顺序 |
| GreenMail | 在独立本地邮箱中重建已确认投递，逐封核对地址、Message-ID、正文、UID 和已读状态。尚有投递结果不明的邮件时拒绝冻结 |
| Matrix、Radicale | 按历史顺序重建私聊、群消息和各版文档。验证发件人和正文后把旧事件标识映射到新实例。逐个参会人核验日历项 |
| Gitea | 新建私有仓库，按回执顺序重建原生 Issue、评论、候选提交、PR 与评审。校验提交、分支和业务编号。Git 的技术时间只为稳定对象身份，业务时间以仿真时钟为准 |
| 工作区、浏览器 | 各分支独立复制文件并校验内容哈希。浏览器在离线环境中读取同一批归档公告 |

重建发生在员工激活前，不能新增业务操作或模型调用。分支从下一工作日开始，拥有自己的完整历史。单独执行 `verify` 会从第 0 天离线重放，在每个分支点核对数据库、轨迹和回执前缀。旧版没有记录可重建的仓库身份，保留离线重放能力。运行中断留下的部分进度不作为快照。

## 复现流程

按[安装说明](normal-services.md)准备服务和模型配置，在仓库根目录使用未占用的新目录。以下命令依次运行 1 天、追加 4 天、追加 5 天。第 6 到 10 天没有预排的新外部资料，员工仍可协作和处理待办。

```bash
export PYTHONPATH=src
py=.venv/bin/python
root=var/maturation
envfile=.env.experiments
"$py" -m morpheus create "$root/company" --config config/simulation/enterprise.yaml

audit_day() {
    "$py" scripts/audit_smoke.py "$root/day$1" --company "$root/company" --days "$1" > "$root/audit$1.json" &&
    "$py" -m morpheus freeze "$root/snapshot$1" --run "$root/day$1" &&
    "$py" -m morpheus verify-snapshot "$root/snapshot$1"
}

"$py" -m morpheus run "$root/day1" --company "$root/company" \
    --days 1 --rounds 2 --workers 8 --env-file "$envfile"
audit_day 1 || exit 1
"$py" -m morpheus resume "$root/day5" --snapshot "$root/snapshot1" --days 4 --env-file "$envfile"
audit_day 5 || exit 1
"$py" -m morpheus resume "$root/day10" --snapshot "$root/snapshot5" --days 5 --env-file "$envfile"
audit_day 10 || exit 1
"$py" -m morpheus evaluate "$root/day10" > "$root/evaluation10.json"
```

`resume --days` 指追加天数，企业配置可覆盖 30 个工作日。达到上限后仍可重放。重放只使用原回执，重新请求在线模型可能得到另一条轨迹。模型或决策错误令在线命令返回 1，分支只对新增区间返回该状态。保留完整归档后再检查具体错误，不能用重放成功代替模型质量评价。

以下两组共用同一个第 10 日快照。实验组只给研发经理一条培训反馈，由员工判断是否处理。两组均不指定工具调用、发布动作或预期结果。

```bash
"$py" -m morpheus resume "$root/control" --snapshot "$root/snapshot10" --days 2 --env-file "$envfile"
"$py" -m morpheus resume "$root/practice" --snapshot "$root/snapshot10" --days 2 --env-file "$envfile" \
    --project-notice release '轮岗培训反馈，几位新人参照共享助手现行的《业务结论核验》后，仍把候选分支的测试通过写成已经正式发布。质控组希望今后接手的人能分清验证范围、批准记录和实际生效状态。请你作为规程维护负责人评估现行检查项是否够用，是否修订、如何处理由你决定。'
for branch in control practice
do
    "$py" scripts/audit_smoke.py "$root/$branch" --company "$root/company" --days 12 > "$root/$branch-audit.json" || exit 1
done
"$py" scripts/audit_branches.py "$root/snapshot10" "$root/control" "$root/practice" > "$root/branches.json"
```

[分支核验](../scripts/audit_branches.py)要求各分支具有相同父快照、已发生的事件和调用、原模型计量、员工名单、轮次、并发数与追加天数。输出只统计分支后的工作。历史材料和通信正文按读者与精确版本去重，Git 读取按有回执的服务操作计数。通知确实进入谁的观察、发生过几次委托、写入、读取和变更均分别呈现。一次配对无法区分新输入和模型随机性各自的影响。
