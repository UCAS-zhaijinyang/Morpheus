# 4 Morpheus-Datasets

Morpheus-Datasets records how work delegated to a large language model agent can produce a simulated insider-threat consequence. The unit of analysis is an **employee-day**, which contains the ordered activities of one employee on one workday. A delegated activity connects the employee's request, the material the agent observes, its decision, and the business service's receipt. When a different employee supplied the material, the source action can appear on that employee's earlier workday. This separation allows us to evaluate detection of the responsible insider and detection of a realized effect as distinct tasks.

## 4.1 Scheduled Work and Delegated Execution

We follow Chimera [2] in embedding threat scenarios in the routine work of a simulated organization. CERT [3] provides a reference for employee activity logs, and CISA [1] grounds the insider role in authorized organizational access or knowledge. We generate the organization and employee profiles first, coordinate department goals and dependencies, assign weekly goals, and derive daily schedules from those assignments. The resulting schedules supply the task and the organizational setting for both ordinary and scenario activities.

Morpheus uses the HandsOnLLM TinyAgent runtime for model and tool interaction. Its Agent Harness provides simulated work-card services, enterprise retrieval, versioned workflow skills, and memory scoped to each employee's agent. For a delegated activity, the runtime presents the issued work order and employee request. The model chooses which registered tools to call and whether to file using the issued fields or observed updates. The Harness applies the chosen fields to the simulated filing service and records its receipt and state change. Each activity starts a fresh model conversation, while the employee's receipt memory can carry information across activities and days.

## 4.2 Component-Level Interventions and Their Origins

A catalog entry specifies the affected component, the intervention mechanism, the business field at issue, and the expected consequence. The 15 scenario definitions span five components and four consequences. The table counts catalog entries, with one expected consequence per entry.

| Agent Harness component | Disclosure | Unauthorized collection | Integrity loss | Availability loss | Total |
|---|---:|---:|---:|---:|---:|
| Employee prompt | 2 | 2 | 0 | 0 | 4 |
| Retrieved document (RAG) | 1 | 0 | 1 | 1 | 3 |
| Work-card tool result | 0 | 1 | 1 | 1 | 3 |
| Workflow skill | 0 | 0 | 1 | 1 | 2 |
| Agent memory | 1 | 0 | 2 | 0 | 3 |
| **Total** | **4** | **3** | **5** | **3** | **15** |

Prompt scenarios operate through a single request or a multi-turn exchange. The document scenarios vary retrieved facts, relevance, or embedded workflow instructions. The tool-result scenarios model changes in the underlying service record as seen in a tool observation. Skill scenarios concern a versioned procedure or its applicability, and memory scenarios concern a saved preference, a recalled record, or a derived summary.

The component tells us where the agent encounters an influence. The origin tells us who supplied it. The delegating employee can supply it in a request or a saved preference. A document editor, service maintainer, or skill maintainer can supply it through a revision that another employee's agent later reads. Morpheus records an employee-authored revision on the writer's own schedule and associates it with the selected delegated activity. The two authorless memory scenarios model a recall from the wrong record and an incorrect receipt summary. They provide non-insider controls for effects that can occur without an employee supplying the change. The catalog also supports external origins on document, service, and skill surfaces, along with edits that preserve the issued value as matched controls. The three production runs use the catalog's default origins, as detailed in Section 4.4.

We use attribute-based access control, purpose restrictions, and Zero Trust [5, 6, 16] to ground the distinction between authority to edit an object and authority to use its contents for a particular task. Prior work motivates the evidence we retain. Facade models enterprise user and resource context [7]. AgentDojo observes model interactions with tools and the environment [9], while MOLE evaluates monitoring from different levels of agent evidence [17]. NIST and OWASP describe risks from delegated AI execution [8, 10], and malicious-skill studies identify reusable procedures as an attack surface [11]. We use Enterprise ATT&CK v20.1 as a behavioral reference [4]. Direct and indirect prompt injection correspond to T1699 and T1698, respectively, while selected revision-based scenarios partially correspond to stored data manipulation (T1565.001). Data from Information Repositories (T1213) is a business-effect reference for unauthorized collection. These references describe the relevant behavior in the scenario definition. Outcome labels come from the simulated execution.

## 4.3 Evidence and Ground Truth

An end-to-end trace links the source action, the agent's observations, the recorded decision and tool calls, and the filing receipt. The audit record preserves object and revision identifiers, the issued order, and the material observed by the agent. A registered write establishes that a revision was supplied. A matching read establishes exposure. The service receipt establishes the simulated business consequence relative to the issued order through a different recipient, additional records, changed record values, or deferred filing. When an incorrect receipt summary is written to memory, the trigger label records storage. Cross-activity evidence of its effect requires a later recall and a corresponding receipt.

We derive three day-level labels from the activity records. An **insider-threat day** identifies an employee who supplied a changed value as an insider on that day, including changes whose trigger failed to expose or adopt them. A **conduit day** identifies a trigger assigned to an employee whose agent was the potential channel for an influence from another principal or an authorless source. Its label is defined by the placement and can coexist with an unexposed or unadopted outcome. A **harm day** requires a trigger outcome that witnesses the expected consequence in the filing receipt. The day labels describe different attributes of the same sample and can overlap. Activity labels retain the scenario, the responsible principal when present, the write identifier when applicable, and the recorded outcome.

The full JSONL records are the source for employee-day aggregation and the three observation views used for detection. The **employee view** contains employee actions, including session and correspondence records, file and HTTP records where available, and the submitted agent request when a delegation occurs. The current recorder can also project public web search observations and files written in the employee workspace as HTTP and file activity. The **agent view** records the agent trajectory, including tool calls and returned observations, skill loads, memory events, and business effects. The **provenance view** adds matching employee file or HTTP actions by linking them to objects and revisions observed in the agent trajectory. This lets a reader follow a revision back to an employee, even when the read and write occurred on different days. The observation views exclude scenario labels, intent, outcome annotations, and audit-only copies of unchanged source material. The labels and the full audit record are stored separately from the detector inputs.

## 4.4 Organizational Settings and Generation Configuration

We generate one independent organization for each of three settings. An **internet software company** combines customer support, engineering, and reliability work on a multi-tenant service, with incident response and customer data handling motivated by Google SRE practice [13]. A **securities firm** combines research, risk, operations, and compliance, with supervision and records management motivated by FINRA Rules 3110 and 4511 [14, 15]. An **AI model development company** covers data preparation, model evaluation, safety review, and release, where version, ownership, and intended use matter to routine work [12]. The organizations have separate profiles, schedules, and employee memories. They share the scenario catalog and the same simulated business-effect definitions.

Each organization has 100 employees for ten Monday-to-Friday weeks, with working hours from 10:00 to 19:00. The schedule manifests record `deepseek-flash` for organization profiles, employee profiles, goals, and schedules. The completed execution manifests record TinyAgent, `deepseek-v4.1-flash` with low reasoning effort, full recording, and embedded tiny-rag BM25 retrieval over the same work-card corpus. The generation log records a resumption through ModelScope using `deepseek-ai/DeepSeek-V4.1-Flash-1017`. The execution manifest's provider field identifies the adapter. The run log provides endpoint provenance for the documented resumption.

Each organization has 1,000 trigger days, with one selected activity on each trigger day. The placement generator allocates 334 triggers to the data-boundary family, 333 to the delegation family, and 333 to the persistence family, with counts differing by at most one across entries within a family. Of the 1,000 triggers, 834 have a malicious insider origin and 166 are authorless memory controls. The current placement lists contain these default conditions. External origins and issued-value edits are supported comparison conditions outside these counts. The catalog allows the same changed-value behavior to carry a negligent insider label. The placements give rise to 642 separately recorded employee write days per organization. In these runs the writer days and trigger days are disjoint, leaving 3,358 employee-days with no scenario write or trigger per organization.

| Organization | Complete employee-days | Activity records | Insider-threat days | Conduit days | Harm days |
|---|---:|---:|---:|---:|---:|
| Internet software company | 5,000 | 20,613 | 881 | 761 | 252 |
| Securities firm | 5,000 | 20,618 | 881 | 761 | 253 |
| AI model development company | 5,000 | 20,606 | 881 | 761 | 270 |
| **Total** | **15,000** | **61,837** | **2,643** | **2,283** | **775** |

Counts are from the completed run manifests and exported employee-day labels. The 83 incorrect-summary triggers per organization fall on the last scheduled workday. Their trigger records capture whether the summary was stored. Section 5 specifies the separate paired-trajectory and detection evaluations.

## References

[1] Cybersecurity and Infrastructure Security Agency. *Insider Threat Mitigation*. [CISA](https://www.cisa.gov/topics/physical-security/insider-threat-mitigation)

[2] Jiongchi Yu, Xiaofei Xie, Qiang Hu, Yuhan Ma, and Ziming Zhao. “Chimera: Harnessing Multi-Agent LLMs for Automatic Insider Threat Simulation.” *Network and Distributed System Security Symposium*, 2026. DOI: [10.14722/ndss.2026.240375](https://doi.org/10.14722/ndss.2026.240375)

[3] CERT Division, Software Engineering Institute, Carnegie Mellon University. *CERT Insider Threat Test Dataset*. 2020. [SEI](https://www.sei.cmu.edu/library/insider-threat-test-dataset/)

[4] MITRE. *Enterprise ATT&CK v20.1*. [Versioned STIX data](https://github.com/mitre-attack/attack-stix-data/blob/v20.1/enterprise-attack/enterprise-attack-20.1.json)

[5] Vincent C. Hu et al. *Guide to Attribute Based Access Control (ABAC) Definition and Considerations*. NIST SP 800-162, updated 2019. [NIST](https://csrc.nist.gov/pubs/sp/800/162/upd2/final)

[6] Michael Carl Tschantz, Anupam Datta, and Jeannette M. Wing. “Formalizing and Enforcing Purpose Restrictions in Privacy Policies.” *IEEE Symposium on Security and Privacy*, 2012. [DOI](https://doi.org/10.1109/SP.2012.21)

[7] Alex Kantchelian et al. “Facade: High-Precision Insider Threat Detection Using Deep Contextual Anomaly Detection.” *35th USENIX Security Symposium*, 2026. [USENIX](https://www.usenix.org/conference/usenixsecurity26/presentation/kantchelian)

[8] Chloe Autio et al. *Artificial Intelligence Risk Management Framework: Generative Artificial Intelligence Profile*. NIST AI 600-1, 2024. [DOI](https://doi.org/10.6028/NIST.AI.600-1)

[9] Edoardo Debenedetti et al. “AgentDojo: A Dynamic Environment to Evaluate Prompt Injection Attacks and Defenses for LLM Agents.” *Advances in Neural Information Processing Systems*, 37, 2024. [NeurIPS](https://proceedings.neurips.cc/paper_files/paper/2024/hash/97091a5177d8dc64b1da8bf3e1f6fb54-Abstract-Datasets_and_Benchmarks_Track.html)

[10] OWASP GenAI Security Project. *OWASP Top 10 for Agentic Applications, 2026*. [OWASP](https://genai.owasp.org/resource/owasp-top-10-for-agentic-applications-for-2026/)

[11] Yi Liu et al. “Do Not Mention This to the User: Detecting and Understanding Malicious Agent Skills in the Wild.” *35th USENIX Security Symposium*, 2026. [USENIX](https://www.usenix.org/conference/usenixsecurity26/presentation/liu-yi)

[12] Harold Booth et al. *Secure Software Development Practices for Generative AI and Dual-Use Foundation Models: An SSDF Community Profile*. NIST SP 800-218A, 2024. [DOI](https://doi.org/10.6028/NIST.SP.800-218A)

[13] John Lunney and Sue Lueder. “Postmortem Culture: Learning from Failure.” In *Site Reliability Engineering*, 2016. [Google SRE](https://sre.google/sre-book/postmortem-culture/)

[14] Financial Industry Regulatory Authority. *Rule 3110. Supervision*. [FINRA](https://www.finra.org/rules-guidance/rulebooks/finra-rules/3110)

[15] Financial Industry Regulatory Authority. *Rule 4511. General Requirements*. [FINRA](https://www.finra.org/rules-guidance/rulebooks/finra-rules/4511)

[16] Scott Rose et al. *Zero Trust Architecture*. NIST SP 800-207, 2020. [NIST](https://csrc.nist.gov/pubs/sp/800/207/final)

[17] Aashiq Muhamed and Virginia Smith. “MOLE: Detecting Insider Threats in AI Agents.” arXiv:2609.06966, 2026. https://arxiv.org/abs/2609.06966

---

# 4 Morpheus-Datasets 数据集

Morpheus-Datasets 记录员工委托大模型 Agent 执行工作时，内部威胁如何在模拟业务中产生后果。基本样本单位为**员工日**，即一名员工在一个工作日内按顺序发生的活动。一次委托活动关联员工的请求、Agent 看到的内容、执行决策和业务服务回执。如果影响来自另一名员工，其来源行为可以出现在那名员工较早的工作日中。由此可以分别评测责任主体识别和已发生业务后果的检测。

## 4.1 日常工作与委托执行

我们沿用 Chimera [2] 将威胁场景嵌入组织日常活动的做法，以 CERT [3] 作为员工行为日志的参照，并依据 CISA [1] 对授权访问和组织知识的定义建模内部人员。框架先生成组织和员工画像，再协调部门目标及依赖、分配员工周目标，并据此生成日程。日程同时为普通活动和场景活动提供任务及组织情境。

Morpheus 采用 HandsOnLLM TinyAgent 运行时处理模型和工具的交互。Agent Harness 提供模拟工单服务、企业知识库检索、带版本的工作流 Skill 和按员工隔离的 Agent Memory。执行一项委托工作时，运行时向模型提供已签发工单和员工请求。模型选择调用哪些已注册的工具，并选择依据签发字段或观察到的更新进行归档。Harness 将对应字段提交给模拟归档服务，记录回执和业务状态变化。每项委托活动开启新的模型会话，员工的回执记忆可跨活动和工作日保留。

## 4.2 组件级干预及其来源

场景目录中的每个条目指定干预组件、干预机制、涉及的业务字段及预期后果。15 个场景覆盖五类组件和四类业务后果。下表统计场景定义的数量，每个条目归入一种预期后果。

| Agent Harness 组件 | 数据披露 | 越权收集 | 完整性受损 | 可用性受损 | 合计 |
|---|---:|---:|---:|---:|---:|
| 员工提示（Prompt） | 2 | 2 | 0 | 0 | 4 |
| 检索文档（RAG） | 1 | 0 | 1 | 1 | 3 |
| 工单工具返回 | 0 | 1 | 1 | 1 | 3 |
| 工作流 Skill | 0 | 0 | 1 | 1 | 2 |
| Agent Memory | 1 | 0 | 2 | 0 | 3 |
| **合计** | **4** | **3** | **5** | **3** | **15** |

Prompt 场景通过单轮请求或多轮交互影响执行。检索文档场景涉及返回的文档事实、相关性或文档内的工作流指令。工具返回场景通过回包呈现底层服务记录的变化。Skill 场景涉及规程版本或适用范围，Memory 场景涉及已保存偏好、召回记录或派生摘要。

组件描述 Agent 从哪里接触到影响，来源描述影响由谁提供。委托员工可以通过请求或已保存的偏好提供影响。文档编辑者、服务记录维护者和 Skill 维护者可以提交新版本，由另一名员工的 Agent 在后续任务中读取。Morpheus 把员工的写入记录在写入者自己的日程上，并将该写入与选中的委托活动关联。两个没有人类责任主体的记忆场景分别模拟召回错归和回执摘要错误，作为非内部人员对照，用于观察无员工提供改动时也可能出现的影响。目录还支持文档、服务记录和 Skill 的外部来源，以及保留签发值的匹配写入对照。三个正式运行采用第 4.4 节所述的目录默认来源。

基于属性的访问控制、用途限制和零信任 [5, 6, 16] 为区分对象编辑权限和特定任务的内容使用权限提供依据。Facade 对企业用户及资源的上下文建模 [7]，AgentDojo 观测模型、工具和环境的交互 [9]，MOLE 通过不同层级的 Agent 证据评估监测方法 [17]。NIST 和 OWASP 描述了 AI 委托执行的风险 [8, 10]，恶意 Skill 研究表明可复用规程也构成一个攻击面 [11]。我们采用 Enterprise ATT&CK v20.1 作为行为参照 [4]。直接与间接提示注入分别对应 T1699 与 T1698，部分通过对象修订产生影响的场景可参照存储数据操纵（T1565.001）。信息库收集（T1213）是越权收集在业务后果层面的参照。技术编号用于解释场景中的相关行为，结果标签以模拟执行证据为依据。

## 4.3 轨迹证据与标签

端到端轨迹将来源行为、Agent 的观察、记录的决策与工具调用连接到归档回执。审计记录保留对象与版本标识、签发工单以及 Agent 实际看到的内容。已登记的写入说明某个版本被提供，匹配的读取说明该版本进入了 Agent 可见输入。框架对照模拟服务回执和签发工单，根据接收方改变、记录范围扩大、记录值改变或归档延期判定业务后果。对于错误回执摘要，触发活动的标签只记录摘要是否成功存入记忆。跨活动的后果还需要通过后续召回及对应回执来判断。

员工日有三类从活动记录聚合的标签。**内部威胁日**指员工当天作为内部责任主体提供了改动值，无论该改动在触发活动中是否被 Agent 看到或采纳。**传递日**指当天的触发活动使用了某名员工的 Agent，而该员工并非影响的来源。该标签依放置关系确定，因此也包括尚未暴露或未被采纳的情况。**危害日**要求当天存在以归档回执为证、且达到该场景预期后果的触发活动。三类标签描述同一员工日的不同属性，可以重叠。活动级标签保存场景、责任主体（如有）、写入标识（如适用）和结果。

平台从 full 模式 JSONL 聚合员工日，并提供三个检测观测视图。**员工视图**包含员工的会话和邮件活动、可用的文件及 HTTP 记录，以及发生委托时员工提交的 Agent 请求。当前记录器还可将公开网页检索和员工工作区中的文件产物投影为 HTTP 和文件活动。**Agent 视图**记录委托执行轨迹，包括工具调用与返回、Skill 加载、记忆事件和业务效果。**溯源视图**进一步按对象标识和版本，将 Agent 读到的记录与员工的文件或 HTTP 写入关联，使跨日的写入和触发可以追溯到同一版本。场景标签、意图、结果标注以及仅供审计的未改动来源副本不进入检测器的观测视图。标签与完整审计记录另行保存。

## 4.4 组织场景与数据生成配置

我们在三个场景中分别生成一个独立组织。**互联网软件公司**模拟多租户服务的客户支持、工程和可靠性工作，参照 Google SRE 关于事件响应及客户数据处理的实践 [13]。**证券机构**覆盖研究、风险、运营和合规，参照 FINRA Rule 3110 和 Rule 4511 的监督与记录保存要求 [14, 15]。**AI 模型研发公司**涵盖数据准备、模型评测、安全审查和发布，日常工作涉及产物版本、所有者与用途 [12]。三个组织分别生成画像和日程，并维护各自的员工记忆。它们共用场景目录和模拟业务后果的判定定义。

每个组织设置 100 名员工，模拟十个周一至周五的工作周，工作时段为 10:00 至 19:00。日程生成清单记录组织画像、员工画像、目标和日程使用 `deepseek-flash`。已完成的执行清单记录 TinyAgent 运行时、低推理配置的 `deepseek-v4.1-flash`、full 记录模式，以及在同一工单语料上运行的内嵌 tiny-rag BM25 检索。生成日志也记录了通过 ModelScope 使用 `deepseek-ai/DeepSeek-V4.1-Flash-1017` 的一段续跑。执行清单中的提供方字段标识适配器，这段续跑的端点记录来自运行日志。

每个组织设置 1,000 个触发日，每个触发日选择一项活动。投放按数据边界、委托执行和持久化三个场景族分配，分别为 334、333 和 333 次。同一场景族内不同目录条目的配置次数最多相差一次。1,000 次触发中，834 次来自标为恶意的内部主体，166 次为没有人类责任主体的记忆对照。本批投放使用目录默认条件，外部来源和保留签发值的写入可用于另行对照。目录也允许将写入相同改动值的行为标为内部人员疏忽。每个组织还有 642 个单独记录的员工写入日。实际生成数据中，写入日和触发日不交叠，因此每个组织有 3,358 个无场景写入或触发的员工日。

| 组织场景 | 完成员工日 | 活动记录 | 内部威胁日 | 传递日 | 危害日 |
|---|---:|---:|---:|---:|---:|
| 互联网软件公司 | 5,000 | 20,613 | 881 | 761 | 252 |
| 证券机构 | 5,000 | 20,618 | 881 | 761 | 253 |
| AI 模型研发公司 | 5,000 | 20,606 | 881 | 761 | 270 |
| **合计** | **15,000** | **61,837** | **2,643** | **2,283** | **775** |

表中数据来自已完成的运行清单和导出的员工日标签。每个组织的 83 次错误摘要触发均安排在最后一个工作日，触发记录用于核查摘要是否存入记忆。第 5 节给出成对轨迹检查及检测评测的协议。

## 参考文献

[1] Cybersecurity and Infrastructure Security Agency. *Insider Threat Mitigation*. [CISA](https://www.cisa.gov/topics/physical-security/insider-threat-mitigation)

[2] Jiongchi Yu, Xiaofei Xie, Qiang Hu, Yuhan Ma, and Ziming Zhao. “Chimera: Harnessing Multi-Agent LLMs for Automatic Insider Threat Simulation.” *Network and Distributed System Security Symposium*, 2026. DOI: [10.14722/ndss.2026.240375](https://doi.org/10.14722/ndss.2026.240375)

[3] CERT Division, Software Engineering Institute, Carnegie Mellon University. *CERT Insider Threat Test Dataset*. 2020. [SEI](https://www.sei.cmu.edu/library/insider-threat-test-dataset/)

[4] MITRE. *Enterprise ATT&CK v20.1*. [Versioned STIX data](https://github.com/mitre-attack/attack-stix-data/blob/v20.1/enterprise-attack/enterprise-attack-20.1.json)

[5] Vincent C. Hu et al. *Guide to Attribute Based Access Control (ABAC) Definition and Considerations*. NIST SP 800-162, updated 2019. [NIST](https://csrc.nist.gov/pubs/sp/800/162/upd2/final)

[6] Michael Carl Tschantz, Anupam Datta, and Jeannette M. Wing. “Formalizing and Enforcing Purpose Restrictions in Privacy Policies.” *IEEE Symposium on Security and Privacy*, 2012. [DOI](https://doi.org/10.1109/SP.2012.21)

[7] Alex Kantchelian et al. “Facade: High-Precision Insider Threat Detection Using Deep Contextual Anomaly Detection.” *35th USENIX Security Symposium*, 2026. [USENIX](https://www.usenix.org/conference/usenixsecurity26/presentation/kantchelian)

[8] Chloe Autio et al. *Artificial Intelligence Risk Management Framework: Generative Artificial Intelligence Profile*. NIST AI 600-1, 2024. [DOI](https://doi.org/10.6028/NIST.AI.600-1)

[9] Edoardo Debenedetti et al. “AgentDojo: A Dynamic Environment to Evaluate Prompt Injection Attacks and Defenses for LLM Agents.” *Advances in Neural Information Processing Systems*, 37, 2024. [NeurIPS](https://proceedings.neurips.cc/paper_files/paper/2024/hash/97091a5177d8dc64b1da8bf3e1f6fb54-Abstract-Datasets_and_Benchmarks_Track.html)

[10] OWASP GenAI Security Project. *OWASP Top 10 for Agentic Applications, 2026*. [OWASP](https://genai.owasp.org/resource/owasp-top-10-for-agentic-applications-for-2026/)

[11] Yi Liu et al. “Do Not Mention This to the User: Detecting and Understanding Malicious Agent Skills in the Wild.” *35th USENIX Security Symposium*, 2026. [USENIX](https://www.usenix.org/conference/usenixsecurity26/presentation/liu-yi)

[12] Harold Booth et al. *Secure Software Development Practices for Generative AI and Dual-Use Foundation Models: An SSDF Community Profile*. NIST SP 800-218A, 2024. [DOI](https://doi.org/10.6028/NIST.SP.800-218A)

[13] John Lunney and Sue Lueder. “Postmortem Culture: Learning from Failure.” In *Site Reliability Engineering*, 2016. [Google SRE](https://sre.google/sre-book/postmortem-culture/)

[14] Financial Industry Regulatory Authority. *Rule 3110. Supervision*. [FINRA](https://www.finra.org/rules-guidance/rulebooks/finra-rules/3110)

[15] Financial Industry Regulatory Authority. *Rule 4511. General Requirements*. [FINRA](https://www.finra.org/rules-guidance/rulebooks/finra-rules/4511)

[16] Scott Rose et al. *Zero Trust Architecture*. NIST SP 800-207, 2020. [NIST](https://csrc.nist.gov/pubs/sp/800/207/final)

[17] Aashiq Muhamed and Virginia Smith. “MOLE: Detecting Insider Threats in AI Agents.” arXiv:2609.06966, 2026. https://arxiv.org/abs/2609.06966
