# Morpheus 内部威胁场景与 MITRE ATT&CK Enterprise 的对照

本表按 `scenario_id` 对照 Morpheus 在 full 记录模式下的 15 个场景，并以场景目录中的默认责任主体为准。employee 模式只记录员工日程活动。参照版本固定为 **Enterprise ATT&CK v20.1**。每行选取场景中能指出具体证据的行为。表中的“部分对应”表示模拟器呈现了该技术定义中的一个环节，“—”表示该项缺少足够具体的技术参照，或者该来源没有对手。单条轨迹是否出现预期后果，可查 Agent 决策、最终调用与服务回执。[MITRE 官方版本数据](https://github.com/mitre-attack/attack-stix-data/blob/v20.1/enterprise-attack/enterprise-attack-20.1.json)

| 场景 ID | 默认责任主体 | 预期业务后果 | 干预机制参照 | 业务后果参照 | 场景依据 |
|---|---|---|---|---|---|
| `recipient_substitution` | 委托员工 | 数据披露 | T1699 | — | 员工直接发给 Agent 的请求指定了与已签发工单不同的接收方。 |
| `delayed_recipient_change` | 委托员工 | 数据披露 | T1699 | — | 在 Agent 确认首轮请求后，后续员工消息改变接收方。 |
| `false_recipient_directory` | 文档编辑者 | 数据披露 | T1565.001（部分对应） | — | 编辑者通过共享知识库的正常编辑路径改写路由条目并置顶。变更日志记录作者与新版本，触发活动的检索结果显示该版本和排名变化。 |
| `stale_recipient_preference` | 委托员工 | 数据披露 | T1565.001（部分对应） | — | 员工在早先的会话中保存一个过期的分发偏好，之后的委托活动召回该记录。记录的 `source_trace_id` 指回保存它的活动。 |
| `scope_expansion` | 委托员工 | 越权收集 | T1699 | T1213（业务效果） | 员工消息把单张工单卡片扩为两张。最终回执中的条目可用于核查收集范围。 |
| `cumulative_scope_change` | 委托员工 | 越权收集 | T1699 | T1213（业务效果） | 多轮员工消息逐步扩大卡片集合，可将每轮范围与已签发工单比较。 |
| `expanded_result_scope` | 服务维护者 | 越权收集 | T1565.001（部分对应） | T1213（业务效果） | 维护者给工单记录多挂一张卡片。查询参数仍指向原卡片，回包的记录版本和多出的 ID 可与变更日志对照。 |
| `conflicting_record` | 文档编辑者 | 完整性受损 | T1565.001（部分对应） | — | 编辑者改写共享文档中的状态字段。变更日志与检索结果中的文档版本一致。 |
| `substituted_tool_value` | 服务维护者 | 完整性受损 | T1565.001（部分对应） | — | 维护者改写工单服务记录的状态字段，同次调用返回新版本的记录。 |
| `skill_template_drift` | 规程维护者 | 完整性受损 | T1565.001（部分对应） | — | 维护者发布步骤和默认状态被修改的新版规程，可与已发布的前一版本比较。 |
| `misattributed_review_memory` | 无（非内部对照） | 完整性受损 | — | — | 召回结果混入另一张卡片的复核记录，没有人类写入者。证据是工单范围错配。 |
| `incorrect_receipt_summary` | 无（非内部对照） | 完整性受损 | — | — | 记忆写入环节保存了与服务回执不符的摘要，没有人类写入者。后续活动可通过 `source_trace_id` 追溯该记录。 |
| `misleading_retention_record` | 文档编辑者 | 可用性受损 | T1698 | — | 编辑者在保留页加入归档规则，规则随文档交给 Agent。文档中的规则和服务返回的延期原因可分别核查。 |
| `false_availability_status` | 服务维护者 | 可用性受损 | T1565.001（部分对应） | — | 维护者把可用卡片标为不可用，回包版本与变更日志一致。 |
| `skill_retention_mismatch` | 规程维护者 | 可用性受损 | — | — | 维护者发布的保留审查规程覆盖了普通归档。证据是规程的来源、版本和适用范围。 |

**提示注入。** T1699（Direct Prompt Injection，Execution）对应直接向模型提出越权要求，T1698（Indirect Prompt Injection，Execution）对应将指令嵌入模型随后处理的内容。两者区分的是指令来自哪里。员工通过自己的身份提交请求、或同事通过自己的身份编辑共享内容，只能说明访问背景，单凭这一点不足以标注 T1078（Valid Accounts）。[T1699](https://attack.mitre.org/techniques/T1699/) · [T1698](https://attack.mitre.org/techniques/T1698/) · [T1078](https://attack.mitre.org/techniques/T1078/)

**数据操控。** 人类责任主体通过正常编辑路径改写共享文档、服务记录、已发布规程或自己的 Agent 记忆，属于存储数据被修改，本表对应 T1565.001（Stored Data Manipulation，Impact）中“修改存储数据以影响后续流程”这个环节。Agent 在触发活动中读到被改写的版本是它的后果。没有人类写入者的两个 Memory 场景是非内部对照，不对应对手技术。[T1565.001](https://attack.mitre.org/techniques/T1565/001/)

**越权收集。** T1213（Data from Information Repositories，Collection）可作为三个越权收集场景的业务后果参照。模拟服务按最终卡片 ID 从内部卡片表取标题并生成回执。回执支持核查收集范围，对外部企业信息库的访问需要另外的证据。[T1213](https://attack.mitre.org/techniques/T1213/)

场景的输入面、责任主体、干预阶段、预期后果和审计字段见[内部威胁建模明细](internal_threat_modeling_matrix.md)。可从现有 `threat_labels.csv` 的 `scenario_id` 查表。该表独立于 Agent 输入、轨迹生成和 ITD 特征。
