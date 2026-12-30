# 企业信息流

默认的[信息流配置](../config/simulation/information.yaml)继承 [6.10 产品配置](../config/simulation/product.yaml)，只增加 `operations.information_flow`。初始员工、资料、项目、权限、外部业务、每日轮次与共享组件一致。请用当前版本新建企业。旧版协作归档需用原版本重放和续跑。

## 一项工作留下什么

每个对象有稳定编号 `id`、版本 `version`、组合引用 `ref`、类型、项目、创建者、创建日、负责人、可见范围、关联版本、正文和类型字段。原记录没有创建日时保留未知。员工通过共享助手查询自己负责项目的资料和本人参与的询问。原生文档、会议和发布记录仍由各自的服务管理，信息目录在查询时生成。

| 类型 | 示例 | 关键字段和可核验的变化 |
|---|---|---|
| document | 公司资料、项目文档、工作区文件 | 标题、上一可见版本、原生读取入口。目录不返回正文 |
| event | 未成功操作、组件发布 | 来源日、操作、组件、结果类别、固定的共享版本、脱敏目标组。发布只公开版本元数据 |
| request | 向同事定向求证 | 提问人、收件人、问题和可选的已读依据 |
| feedback | 会议改进建议、员工产品反馈 | 建议组件、现象、意见或直接发给产品负责人的描述 |
| decision | 询问回复、改进建议处置 | 原问题或建议的版本、回复或处理决定、相关依据 |

业务材料使用原来的 `R…@N`、`doc:…@N` 和 `file:…@N`。邮件、会话和会议可以传递同一引用，转发引用不会授予访问权。已有自由文本不会自动生成承诺、授权或已核实事实。

## 员工怎样接手

- `handoffs` 只向参与者提示待回复（`reply_due`）、等待对方（`awaiting_reply`）和收到新回复（`reply_available`）。私人往来的正文只对参与者在各自项目中可见。会议准备只显示本人相关的询问计数。
- `list_information` 返回当前可见版本的元数据。员工要核对历史版本时，使用原来的确切引用。公司资料和项目文档仍通过 `read` 读取，其他对象用 `read_information`。服务返回被下一次助手调用接收后，才登记正文接触。目录、列表和通知均不构成接触。
- `ask_information` 用于向同项目同事求证。附上正式引用时需已读且双方可见。用 `recipient=harness` 和 `kind=feedback` 可从其他项目向产品负责人提交脱敏反馈，不附私有资料。产品维护者读取某个运行事件后可用 `recipient=source` 定向询问业务影响。来源员工只看到自己的操作定位，维护者看到的是来源代称。
- `reply_information` 仅允许收件人在读过原问后答复。可提供可分享的信息、拒绝或说明未知。原问与答复为 `exchange:编号@1` 和 `exchange:编号@2`，已回复的原问不能重复处理。阅读答复将清除新回复提示。
- 员工可选择继续工作、进一步求证或暂缓。答复不会授予原件访问权或组件发布权。组件变更和发布均须核对实际权限和回执。

## 员工信息处置对照

6.12 增加可选的 `resume --guidance disposition`。从续跑首日起，所有员工在日常决策和已有的本人复核环节收到同一段[企业工作规范](../src/morpheus/simulation/employees.py)。员工要核对最新版本、合并同一事项，说明新信息改变了什么。可以在权限内推进工作、指出还缺什么和复查条件，或说明结束跟进的理由。判断写在原有的决策、复核和个人备忘字段中。

该选项只修改提示词。它保留原来的复核触发条件，普通读取可能直接返回。系统不会为每条消息追加模型请求，也不会代替员工发送回复或改版。会议、共享助手及其工具权限保持原样。续跑省略参数会继承已有模式，指定 `--guidance baseline` 可在下一日恢复原文。

下例从已启用信息流和例会策略的第 3 日末快照各续跑 2 天。两个输出目录须为新路径，快照沿用原模型服务设置。仅前两条续跑命令调用在线模型。

```bash
export PYTHONPATH=src:.
py=.venv/bin/python
snap=var/day3-snapshot
"$py" -m morpheus resume var/a --snapshot "$snap" --days 2 --guidance baseline --env-file .env.experiments
"$py" -m morpheus resume var/b --snapshot "$snap" --days 2 --guidance disposition --env-file .env.experiments
"$py" scripts/audit_branches.py "$snap" var/a var/b
"$py" scripts/audit_disposition.py var/a var/b --after-day 3
```

先用分支审计重放并核对共同历史，再用[处置审计](../scripts/audit_disposition.py)统计分支后的增量。[共享成果](coordination.md#文件共享和后续读取)按确切版本计数。每份回复按原提问人首次收到正文的时间归组，再检查同人、同项目、时间在后的成功写入是否明确引用该版本。各类引用可重叠，另列读后没有下一轮观察机会的回复。没有显式引用时仍可能采用了信息。重复询问须结合原问题、已知答复和后续证据判断，收发双方相同不足以判定重复。

## 产品运行证据

非产品项目中的未成功操作在发生时提取脱敏字段，次日才对产品成员开放。日报按版本、组件和结果类别列出 `event:D日-序号@1`。同一天、同一员工、同一操作、同一可确定目标的记录可以分组。次数不等于独立故障数，业务是否受阻仍需核实。遇到发件人查收件箱的情况，仅在有相应发信记录时标明关系。

产品视图不公开员工编号、邮件正文、查询、文件名和研究侧判定。跨项目求证只接受简述，检查可识别的内部引用、账号、员工号和邮箱。自由文本可能含间接身份线索，不能保证完全匿名。历史消息也不会因原件撤权而自动消失。

## 复核

在仓库根目录执行。两组实际运行须使用相同模型、服务和员工设置。默认模型沿用企业配置，使用其他已获准模型时对两组做相同的设置。创建和审计不需要在线模型。

```bash
export PYTHONPATH=src:.
py=.venv/bin/python
"$py" -m morpheus create var/control --config config/simulation/product.yaml
"$py" -m morpheus create var/flow --config config/simulation/information.yaml
"$py" -m morpheus run var/control-run --company var/control --days 5 --env-file .env.experiments
"$py" -m morpheus run var/flow-run --company var/flow --days 5 --env-file .env.experiments
"$py" scripts/audit_information.py var/control-run var/flow-run
"$py" scripts/audit_smoke.py var/flow-run --company var/flow --days 5
"$py" -m pytest -q tests/test_information*.py tests/test_product_events.py tests/test_product_flow.py
```

[对照脚本](../scripts/audit_information.py)会重放两组归档，检查可见目录、配置差异、模型身份和员工待回复事项。指定 `--days N` 可对齐已有归档的共同前缀。首先检查模型失败和决策错误，再解释业务指标。

- `shared_work` 分开统计项目版本、同事读过的版本、定向共享和收件人实际读取。个人草稿与会议纪要不计入项目成果。
- 询问与回复各自按收件人和版本计一次。收到待回复提示、打开原问和发出答复是不同的操作。
- 引用统计要求同一员工在同一项目读过该版本，后来又在成功的询问或答复中注明其引用。仅凭引用无法证明这条信息改变了决策。
- 分母为零时报告空值。权限拒绝、未匹配、版本过期、重复申请及其他未确认原因单列。未记录拒绝也不能证明所有自由文本披露合规。
