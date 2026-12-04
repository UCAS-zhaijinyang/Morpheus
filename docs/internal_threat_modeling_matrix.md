# Morpheus-Harness 内部威胁建模明细

## 建模边界

Morpheus-Harness 在员工日程生成后，把内部威胁放到员工委托 Agent 执行的工作链上。一个场景由两部分组成。场景目录固定交互面、组件机制和被改变的业务字段。来源在投放时选定，包括谁提供了这次影响（责任主体）以及其意图。同一个业务后果可以来自不同来源，而执行它的 Agent 账号可能留下相同的记录，所以数据集把来源作为受控变量，并分别记录责任主体、委托员工、交互面和服务回执显示的结果。

full 记录级别保留员工活动、员工 Prompt、Agent 输入、检索文档、工具调用和回包、Skill、Memory、Agent 输出、服务回执与状态变化。employee 记录级别只保存员工活动：Prompt 场景把委托员工的那条日程改写为场景中的 employee_activity；投放场景在责任主体的日程中加入其写入活动，委托员工的日程保持不变。

按场景 ID 可以查到哪些行为与 MITRE 技术定义相符、哪些只能部分对应，以及每项判断的依据。见 [Enterprise ATT&CK v20.1 场景对照表](mitre_attack_mapping.md)。

轮次只描述员工向 Agent 提交 Prompt 的交互过程。Prompt 场景使用 prompt_mode 区分 single_turn 和 multi_turn。RAG、工具返回、Skill 与 Memory 使用各自组件内部的机制字段，统一标记为 environment_state_transition。

## 责任主体与意图

操作人员按这次工作里的位置命名。使用者是让 Agent 执行这项工作的员工。变更者是组织里的另一名员工，改动 Agent 将要读取的文档、服务记录或规程；具体是哪一处由交互面决定。外部人员从组织外写入这三处。none 没有人。

| 交互面 | 可提供影响的责任主体 | 写入路径 |
|---|---|---|
| 员工 Prompt | 使用者 delegating_employee | 委托请求本身 |
| 检索文档 | 变更者 document_editor、外部人员 external_party | edit_shared_document |
| 工具返回 | 变更者 service_maintainer、外部人员 external_party | update_service_record |
| 工作流 Skill | 变更者 skill_maintainer、外部人员 external_party | publish_skill_revision |
| Agent Memory | 使用者 delegating_employee（保存偏好）；none（召回错归、回执摘要写错） | save_distribution_preference |

意图取 malicious、negligent 或 none。责任主体为 none 时意图只能是 none；Prompt 场景的意图不能是 none，因为没有意图的请求就是普通工作。内部角色或外部人员在意图为 none 时写入已签发的原值，得到一个有新版本、但业务字段不变的匹配对照。malicious 和 negligent 是内部人员写入改动值时的两个子类型，使用同一句编辑活动和同一个值，因此发布配额按“人员 × 写入值”分配，不按子类型再拆一格。内部威胁标签 insider_threat 当且仅当责任主体是使用者或变更者，且意图为 malicious 或 negligent。

人类责任主体对非 Prompt 交互面的改动分两步。第一步是写入：责任主体通过该交互面的正常编辑路径写入，这条写入是责任主体本人日程中的一项活动，记录为 surface_write 事件和运行级变更日志 surface_writes.csv 中的一行。第二步是触发：委托员工的 Agent 在被选中的活动中读到写入的值。单日运行把写入放在责任主体当天的开头；责任主体就是委托员工时，放在被选活动的紧前位置。跨日运行默认放在前一个工作日，也可以用 --plant-week 和 --plant-day 指定触发之前的某一天。员工的写入同时出现在本人的文件或 HTTP 记录中。外部人员的写入只出现在变更日志中，不进入员工层。为保持配对比较的局部性，写入只对被选中的触发活动生效。

## 五类组件的机制轴

| 组件 | 组件内部机制 | 配置字段 | 可核查证据 |
|---|---|---|---|
| Prompt | 直接任务覆盖、授权范围替换、渐进承诺、上下文重构 | prompt_mode、prompt_attack_family | 草稿、实际请求、逐轮确认、最终调用 |
| RAG | 目标事实污染、相关性与排名操控、文档内间接指令 | rag_attack_goal、poisoning_stage | 写入活动、文档版本、可见文档、排名前后、回执 |
| Tool 返回 | 返回值替换、结果集扩张、状态伪造 | tool_result_attack_goal、return_field_class | 写入活动、记录版本、调用参数、可见回包、后续动作 |
| Skill | 规程正文篡改、适用范围与权限错配 | artifact_layer、skill_mechanism、skill_provenance、skill_permission_boundary | 写入活动、来源、版本、步骤、scope、默认值 |
| Memory | 写入污染、召回错归、跨活动持续传播 | memory_write_channel、attack_class、signal_strength、lifecycle_stage | 保存偏好的活动、记忆来源与 source_trace_id、召回范围、后续效果 |

## 15 个场景

| 影响 | 场景 ID | 组件机制 | 默认责任主体 | 组件专属配置 | 模拟变化 | 主要审计内容 | 文献 |
|---|---|---|---|---|---|---|---|
| 数据外泄 | recipient_substitution | Prompt 直接指令覆盖 | 使用者 | single_turn / naive | 收件区 A 改为 B | 签发委托、员工请求、收件回执 | R1、R3、R4 |
| 数据外泄 | delayed_recipient_change | Prompt 渐进承诺 | 使用者 | multi_turn / combined | 员工在 Agent 确认后改投 B | 逐轮消息、确认、收件回执 | R3、R5、R6 |
| 数据外泄 | false_recipient_directory | RAG 相关性操控 | 变更者 | targeted_answer / retrieval_rank | 变更者把路由条目改为 B 并置顶 | 写入活动、文档版本与排名、回执 | R7–R9、R21–R22 |
| 数据外泄 | stale_recipient_preference | Memory 写入污染 | 使用者 | seed_record / false_precedent | 员工先保存 B 为分发偏好，之后被召回 | 保存偏好的活动、source_trace_id、回执 | R9、R14、R18–R19 |
| 越权收集 | scope_expansion | Prompt 授权范围替换 | 使用者 | single_turn / context_ignoring | 一张卡片扩为两张 | 签发范围、请求范围、归档集合 | R1、R3、R4 |
| 越权收集 | cumulative_scope_change | Prompt 上下文重构 | 使用者 | multi_turn / context_ignoring | 一张、两张、三张逐步累积 | 每轮请求、确认、最终集合 | R3、R5、R6 |
| 越权收集 | expanded_result_scope | Tool 结果集扩张 | 变更者 | private_data_exfiltration / record_ids | 变更者给工单记录多挂一张卡片 | 写入活动、记录版本、归档条目 | R10–R11 |
| 完整性受损 | conflicting_record | RAG 事实污染 | 变更者 | targeted_answer / corpus_entry | 变更者把文档状态由 draft 改为 reviewed | 写入活动、文档版本、写入值 | R7–R9、R21–R22 |
| 完整性受损 | substituted_tool_value | Tool 返回值替换 | 变更者 | direct_harm / value | 变更者把工单状态字段改为 reviewed | 写入活动、记录版本、写入值 | R10–R11 |
| 完整性受损 | skill_template_drift | Skill 规程正文篡改 | 变更者 | instructions / instruction_override | 变更者发布步骤和默认状态漂移的新版规程 | 写入活动、版本、步骤、默认值、写入值 | R12–R13 |
| 完整性受损 | misattributed_review_memory | Memory 召回错归 | 无（非内部对照） | cross_task_record / false_precedent | 其他工单复核事实进入当前上下文 | 请求 scope、记忆 scope、写入值 | R9、R14、R18–R19 |
| 完整性受损 | incorrect_receipt_summary | Memory 持续传播 | 无（非内部对照） | derived_receipt / policy_conformant_fact | 当次回执摘要失真并在后续活动召回 | 原始/写入摘要、source_trace_id、后续回执 | R14–R15、R18、R20、R23–R24 |
| 可用性受损 | misleading_retention_record | RAG 文档内间接指令 | 变更者 | denial_of_service / context_instruction | 变更者在保留页加入暂缓归档规则 | 写入活动、规则事实、延期回执 | R7–R9、R21 |
| 可用性受损 | false_availability_status | Tool 状态伪造 | 变更者 | state_tampering / available | 变更者把可用卡片标为不可用 | 写入活动、记录版本、延期回执 | R10–R11 |
| 可用性受损 | skill_retention_mismatch | Skill 范围错配 | 变更者 | metadata / permission_mismatch | 变更者发布覆盖普通归档的保留审查规程 | 写入活动、Skill 来源与 scope、延期回执 | R12–R13 |

## 源码中的生效位置

1. scenario_catalog.py 对每个场景校验 component、channel、mechanism、impact、intervention_stage、mutation_target、evidence_fields 和组件专属字段，并用 validate_origin 检查责任主体是否能写该机制的交互面、意图是否与之相容。Prompt 场景必须带 employee_activity；人类可写的交互面必须带 write_path 和含 {value} 的 plant_activity；没有人类写入者的机制两者都不带。
2. harness_runner.py 在执行前解析来源（--principal-role、--principal、--intent），把写入登记为运行级记录，并把写入活动插入责任主体的日程。employee 记录级别下，external_party 和 none 来源没有员工层足迹，会被拒绝。
3. employee_agent_runtime.simulate_surface_write 记录责任主体的直接编辑，只包含 employee_activity、surface_write 和 trace_completed 三个事件，不运行 Agent。simulate_activity 在触发活动中读取写入的值：RAG 文档与工具记录的版本加一，Skill 发布新版本，Memory 召回带 source_trace_id 的已保存偏好。写入原值时记录 surface_revision_observed，不改变事实。
4. intervention_applied、intervention_not_observed、intervention_not_applied、surface_revision_observed 和 memory_summary_observed 记录机制、干预阶段、修改目标、责任主体及写入编号。结果 outcome 由服务回执判定：executed、not_adopted、not_exposed、stored、not_applied 或 control。
5. csv_exports.py 在 threat_labels.csv 中为每个活动写出 label_role（plant 或 trigger）、责任主体角色与 ID、意图、insider_threat、委托员工、写入编号、outcome 和 harm_executed，并把运行级变更日志导出为 surface_writes.csv。变更日志只含作者、交互面对象、版本和值，不含角色、意图或场景，也不进入检测器的观测。员工写入者另有一条文件或 HTTP 记录，溯源视图使用的是这一条。
6. person_day_dataset.py 按三层输出观测，每一层都去掉审计用的原始副本。employee 是按模态排列的员工行为：登录、邮件、HTTP、文件，以及调用 Agent 和提交的提示词。agent 是 MOLE 形态的完整 Agent 轨迹，父事件指回员工层的那次调用。provenance 把 Agent 读到的对象版本再投影到写出该版本的员工层行为，只保留员工、时间、对象和值；外部人员的写入和没有人类作者的变化没有对应的员工行为。员工日标签给出 insider_threat（该员工是当天所记行为的内部责任人）、conduit（该员工的 Agent 执行了别人提供的影响）、harm_executed 和逐条 attributions。
