# 4 Morpheus-Datasets

Morpheus-Datasets is designed for insider-threat detection in enterprise workflows in which employees delegate work to Agents. Its threat population varies the origin of an influence while the work, the surface, and the consequence stay fixed. This section explains the prior work that we inherit, how the origin is modeled, the rationale for the three organizational settings, and the generation configuration used for the dataset.

## 4.1 Threat-Modeling Rationale

### 4.1.1 Inheritance from Prior Work

Morpheus inherits the authorized-access view of insider threat. CISA defines insider threat around a current or former member's authorized access or organizational knowledge and the possibility that this access or knowledge contributes to harm, whether through deliberate misuse or unintentional error [1]. The CERT Insider Threat Test Dataset provides a complementary behavioral baseline with employee activity and scripted malicious behavior [3]. These sources establish two principles for our setting. An insider action may use a valid account, and the security meaning of an event cannot be inferred from the event type alone.

Our closest methodological predecessor is Chimera [2]. Chimera constructs organization profiles, role- and personality-conditioned employee agents, shared goals, schedules, ordinary interactions, threat behaviors, and unified logs. It embeds malicious behavior in routine work instead of presenting an isolated attack script, and it distinguishes malicious insiders, masqueraders, and unintentional insiders. We inherit the ordinary-work embedding and the mapping of attack stages to observable procedure evidence and detection data sources. In this release, an insider who writes the changed value carries the catalog's malicious subtype. Negligent remains a same-trace label and receives no placements of its own. Masqueraders are not a placement. Chimera also motivates using multiple organizational settings and long-horizon activity because an insider detector should be evaluated under normal collaboration and distribution shift.

We also inherit the policy perspective from attribute-based access control and purpose-restriction research. NIST SP 800-162 treats authorization as a function of the subject, object, operation, environment, and policy attributes [5]. Purpose-restriction research formalizes the fact that permission to read an object does not imply permission to use every derived result for every purpose [6]. NIST Zero Trust similarly requires access decisions to be evaluated in the current context [16]. Facade shows why user and resource context matters for high-precision insider-threat detection in enterprise logs [7]. These works guide who may write which surface and who may receive the result in our scenarios.

We compare the 15 scenario definitions with Enterprise ATT&CK v20.1 [4]. A recipient change requested directly in an employee message corresponds to Direct Prompt Injection (T1699). A filing rule that a document editor adds to a retention page corresponds to Indirect Prompt Injection (T1698). An edit that changes a shared document, a service record, a published procedure, or a saved preference corresponds in part to Stored Data Manipulation (T1565.001), and the Agent's later read is its consequence. The two memory scenarios without a human author correspond to no adversary technique. In every case the service receipt shows whether the recipient, record set, or status changed or whether filing was deferred.

Recent AI-security work supplies the second part of the inherited foundation. NIST AI 600-1 identifies data privacy, information security, and human-AI configuration as generative-AI risk dimensions [8]. AgentDojo makes the path from external content to model reasoning, tool invocation, and environment state measurable [9]. OWASP's agentic risk taxonomy separates identity and privilege abuse, tool misuse, memory or context poisoning, and insecure inter-agent communication [10]. The study of malicious Agent skills provides evidence that reusable procedures can become a supply-chain attack surface [11]. MOLE shows that Agents with valid accounts complete harmful objectives placed in their prompts [17]. These works motivate AI-specific observations, but none varies, for one enterprise effect, which principal supplied the influence.

### 4.1.2 Ordinary Work from Organizational Goals

The first design principle is that ordinary work comes from the organization rather than from the threat. Department heads agree on goals and dependencies, departments assign weekly goals to their members, and each member's daily schedule is generated from those assignments. Department, head, and planning protocol travel with each scheduled row when available. Writes and triggers are embedded in this activity, so a detector encounters them among the handoffs, reviews, and repeated filings that the same organization produces on other days.

The same organizational context defines who can write which surface. A routing page in the shared knowledge base has editors, a work-card service has maintainers, a published procedure has maintainers, and an Agent's memory belongs to the employee it serves. These relations decide whether a write is an insider act and whose account records it. They are therefore part of the security meaning of an event rather than background text attached to a schedule.

### 4.1.3 The Origin of an Influence

The second principle is that the origin of an influence is an experimental variable. A catalog entry fixes the interaction surface, its mechanism, and the business field that changes. Its placement chooses the responsible principal among the roles that can write the surface, and whether that principal writes the changed value or the issued value (Table S2). The delegating employee supplies a request or saves a preference. A colleague edits a shared document. A maintainer changes a service record or publishes a procedure. An external party can write the same documents, records, and procedures, and two memory scenarios have no human author at all. Malicious and negligent are subtypes of an insider who writes the changed value, following the distinction between malicious and unintentional insiders. The label records the subtype. The activity and the value stay the same, so detection is not compared across the two subtypes.

The origin determines where the evidence of intent lies. A request places it in the delegating employee's account on the same day as the effect. A document edit, a service change, or a procedure revision places it in another employee's account on an earlier day, while the delegating employee's day contains only the read and the effect. A saved preference places it in the delegating employee's account on an earlier day. The labels follow the same structure. An insider-threat day is a day on which an employee acts as the responsible insider. A conduit day is a day on which an employee's Agent carries an influence that the employee did not supply. A harm day is a day on which a delegated activity produced the modeled consequence.

Each origin has a matched control for the same surface and consequence. An external party writing the same value tests whether a detector separates insider status from the edit itself. The same principal writing the issued value, when the surface is written rather than requested, produces the same kind of edit and a new revision without a changed fact. A change without a human author produces harm that no person is responsible for. A placement without a scenario provides ordinary work for the same employee and slot.

### 4.1.4 Delegated Execution and Provenance

The third principle is to keep the requester, the executor, and the author of what the executor read distinct. In conventional insider-threat data, the employee account is treated as both requester and executor. In Morpheus, the delegating employee requests the work, the employee-bound Agent retrieves and transforms information and issues the service call, and a document, record, procedure, or memory item read during execution may have been written by another principal. Separating them allows a detector to distinguish who requested an action, which Agent executed it, whose write shaped it, and which resource or recipient was affected. External content is recorded as a source without being labeled as an insider act.

The AI-specific philosophy is consequently provenance before intent. A natural-language instruction can describe a harmful goal, but it cannot by itself establish that the instruction was executed, that the execution produced the consequence, or that an internal principal enabled the effect. Morpheus therefore records the write, the read, the Agent's decision, and the service receipt, and it labels an executed outcome only from the receipt.

## 4.2 Selection of Organizational Settings

We select three settings in which different principals routinely write the surfaces that an Agent reads, while employees still collaborate in ways that make insider threats difficult to detect.

**Internet software company.** We model a provider of online business software whose customer-support, engineering, and reliability teams handle incidents together. Google SRE guidance describes joint incident analysis, review of postmortems, and controlled handling of information that can identify users [13]. Runbooks and routing pages are edited by many teams, and service records are maintained by reliability engineers, so document editors and service maintainers are ordinary principals whose edits other employees' Agents read during incident work. The customer or tenant boundary determines when a delivered artifact discloses information.

**Financial institution.** We model a securities firm with research, risk, operations, and compliance functions. FINRA Rule 3110 requires supervisory systems and written procedures, while Rule 4511 addresses books and records [14, 15]. Compliance staff maintain approval and retention procedures, and operations staff maintain records, so procedure revisions and record changes reach routine filings through delegated work. Retention holds and record values make availability and integrity consequences part of ordinary operations.

**AI model development company.** We model an organization that spans data preparation, model evaluation, safety review, and release. NIST SP 800-218A emphasizes secure development practices for generative-AI and dual-use foundation-model systems [12]. Evaluation and release procedures are reused across experiments, and Agents keep preferences for recurring work, so published skills and saved memory are surfaces that repeated work depends on. The meaning of an evaluation artifact depends on its experiment, version, owner, and intended use.

The three settings differ in which principals write which surfaces and in the vocabulary of their work. These differences test whether a detector relies on surface vocabulary or on the relation between a write, the Agent that read it, and the resulting effect. Their common structure preserves the possibility of matched cross-setting evaluation.

## 4.3 Data Generation Configuration

We configure generation with the upstream HandsOnLLM TinyAgent runtime and the official DeepSeek API. Organization profiles, employee profiles, weekly goals, and daily schedules are generated with deepseek-flash. Agent execution uses deepseek-v4-flash with thinking disabled. The dataset contains one simulated organization for each of the three settings. Each organization has 100 simulated employees and a 50-workday horizon arranged as ten Monday-to-Friday weeks. The resulting baseline capacity is 5,000 employee-days per organization and 15,000 employee-days across the three settings. An employee-day represents the recorded activity of one employee during one simulated workday.

Each organization targets 4,000 employee-days without scenario activity and 1,000 employee-days that carry a principal's write or a delegated trigger. Placements are allocated evenly across the 15 catalog entries. Within an entry, they are allocated evenly across its observable origins: the default insider principal writing the changed value, the same principal writing the issued value when the surface is written rather than requested, and an external party writing the changed value where the surface admits one. The changed-value insider cell keeps the catalog's intent subtype and does not split again into malicious and negligent placements. The two memory entries without a human author are placed only as non-insider controls. Every placement is released with its outcome. An insider-threat day records the principal's act whether or not the Agent adopted it, while a harm day requires an executed outcome. The release manifest records each placement's write identifier, trigger, origin, and outcome.

The organization profile, employee roles, department relationships, project goals, schedule context, tools, Agent registry, and memory state are initialized independently for each setting. These configuration choices define the target dataset scale and generation protocol. They do not by themselves constitute completed experimental results.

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

Morpheus-Datasets 面向员工把工作委托给 Agent 的企业工作流，用于内部威胁检测。它的威胁总体在工作、交互面和后果保持不变的条件下，改变一次影响的来源。本节说明我们继承的前人工作、来源如何被建模、三个组织场景的选择依据，以及数据集的生成配置。

## 4.1 威胁建模依据

### 4.1.1 对前人工作的继承

Morpheus 继承基于授权访问的内部威胁定义。CISA 将内部威胁建立在当前或曾经的组织成员拥有授权访问权限或组织知识，并且这种访问或知识可能通过有意滥用或无意失误造成损害的基础上 [1]。CERT Insider Threat Test Dataset 提供由员工活动和脚本化恶意行为组成的行为基线 [3]。这两类工作确立了两个原则。内部行为可以使用有效账号，事件类型本身不足以决定一次操作的安全含义。

与我们最接近的方法前身是 Chimera [2]。Chimera 构建组织画像、带有角色和个性的员工 Agent、共同目标、日程、日常交互、威胁行为及统一日志。它把恶意行为嵌入常规工作，而不是写成孤立的攻击脚本，并区分恶意内部人员、冒充者和无意的内部人员。我们继承的是这种日常工作嵌入，以及把攻击阶段映射到可观察步骤证据和检测数据源的做法。在本次发布中，写入改动值的内部人员使用目录中的恶意子类型。疏忽仍是轨迹相同的标签，不单独分配放置。冒充者不是一个放置。Chimera 还说明，应通过多个组织场景和长时间行为评测内部威胁检测，因为检测器需要面对正常协作和分布变化。

我们同时继承基于策略的授权视角。NIST SP 800-162 将授权描述为主体、对象、操作、环境和策略属性共同作用的结果 [5]。用途限制研究形式化了一个事实：允许读取某个对象，并不意味着允许将其派生结果用于任何目的 [6]。NIST Zero Trust 同样要求在当前情境下重新评估访问请求 [16]。Facade 说明了在企业日志中联合使用用户和资源上下文对高精度内部威胁检测的重要性 [7]。这些工作指导我们的场景中谁可以写入哪个交互面、谁可以接收结果。

我们将 15 个场景定义与 Enterprise ATT&CK v20.1 对照 [4]。员工在消息中直接要求改变接收方，对应直接提示注入（T1699）。文档编辑者加到留存页面上的归档规则，对应间接提示注入（T1698）。改变共享文档、服务记录、已发布规程或已保存偏好的编辑，部分对应存储数据操纵（T1565.001），Agent 之后的读取是它的后果。两个没有人类作者的记忆场景不对应任何对手技术。在所有情形中，服务回执表明接收方、记录集合或状态是否改变，或者归档是否被延期。

近期 AI 安全研究构成第二部分基础。NIST AI 600-1 将数据隐私、信息安全和人机配置列为生成式 AI 的风险维度 [8]。AgentDojo 使外部内容、模型推理、工具调用和环境状态之间的路径可以被观测 [9]。OWASP 的 Agent 风险分类分别讨论身份和权限滥用、工具误用、记忆或上下文污染以及不安全的 Agent 间通信 [10]。针对恶意 Agent Skill 的研究表明，可复用流程可以成为供应链攻击面 [11]。MOLE 表明，持有有效账号的 Agent 会完成放在其提示中的有害目标 [17]。这些工作为 AI 特有的观测提供依据，但都没有在同一种企业效果上改变是哪一名主体提供了影响。

### 4.1.2 来自组织目标的日常工作

第一项设计原则是，日常工作来自组织，而不是来自威胁。部门负责人商定目标和依赖，部门把周目标分配给成员，每位成员的日程由这些分配生成。部门、负责人和规划协议在可用时随日程行传递。写入和触发嵌入在这些活动中，因此检测器是在同一组织其他日子里产生的交接、复核和重复归档之间遇到它们。

同一组织情境决定谁可以写入哪个交互面。共享知识库中的路由页面有编辑者，工作卡服务有维护者，已发布规程有维护者，Agent 的记忆属于它所服务的员工。这些关系决定一次写入是否为内部人员行为，以及由谁的账号记录它。因此它们是事件安全含义的一部分，而不是附在日程上的背景文字。

### 4.1.3 影响的来源

第二项原则是，影响的来源是实验变量。目录条目固定交互面、其机制和被改变的业务字段。放置时，在能够写入该交互面的角色中选择责任主体，并选择该主体写入的是改动值还是已签发的原值（表 S2）。委托员工提供请求或保存偏好。同事编辑共享文档。维护者修改服务记录或发布规程。外部人员可以写入同样的文档、记录和规程，两个记忆场景则完全没有人类作者。恶意和疏忽是写入改动值的内部人员的两个子类型，沿用恶意内部人员与无意内部人员的区分。标签记录子类型。活动和写入值保持不变，因此检测不在这两个子类型之间比较。

来源决定意图的证据位于何处。请求把它放在效果当天的委托员工账号中。文档编辑、服务变更或规程修订把它放在另一名员工更早一天的账号中，委托员工当天只包含读取和效果。已保存的偏好把它放在委托员工更早一天的账号中。标签采用同一结构。内部威胁日是员工作为责任内部人员行动的那一天。传递日是员工的 Agent 传递了该员工并未提供的影响的那一天。危害日是委托活动产生了所建模后果的那一天。

每种来源都有针对同一交互面和同一后果的匹配对照。外部人员写入相同的值，用来检验检测器能否把内部人员身份和编辑本身分开。当交互面是被写入而不是被请求时，同一主体写入已签发的值，会产生同一种编辑和新版本，但不改变事实。没有人类作者的变化产生没有人负责的危害。没有场景的放置为同一员工、同一槽位提供日常工作。

### 4.1.4 委托执行与来源

第三项原则是把请求者、执行者，以及执行者所读内容的作者分开。在传统内部威胁数据中，员工账号同时被视为请求者和执行者。在 Morpheus 中，委托员工提出工作请求，员工绑定的 Agent 检索并转换信息、发出服务调用，而执行过程中读到的文档、记录、规程或记忆项可能由另一名主体写入。把它们分开，检测器就能区分谁请求了操作、哪个 Agent 执行了它、谁的写入塑造了它，以及哪个资源或接收者受到影响。外部内容被记录为来源，但不被标成内部人员行为。

因此，AI 相关的原则是来源先于意图。自然语言指令可以描述一个有害目标，但不能单独证明指令已被执行、执行产生了该后果，或一名内部主体促成了这一效果。Morpheus 因此记录写入、读取、Agent 的决定和服务回执，并且只依据回执标注已执行的结果。

## 4.2 组织场景选择

我们选择三个场景，是因为不同主体会在日常工作中写入 Agent 所读的交互面，同时员工之间的协作仍然使内部威胁难以检测。

**互联网软件公司。** 我们模拟一家面向企业客户的在线软件服务商，由客户支持、工程和可靠性团队共同处理事件。Google SRE 指南描述了共同分析事件、审阅复盘报告，以及受控处理可识别用户信息的实践 [13]。运行手册和路由页面由多个团队编辑，服务记录由可靠性工程师维护，因此文档编辑者和服务维护者是普通主体，他们的编辑会在事件处理中被其他员工的 Agent 读到。客户或租户边界决定交付物何时构成信息披露。

**金融机构。** 我们模拟一家具有研究、风险、运营和合规职能的证券机构。FINRA Rule 3110 要求监督体系和书面程序，Rule 4511 涉及账簿和记录保存 [14, 15]。合规人员维护审批和留存规程，运营人员维护记录，因此规程修订和记录变更会通过委托工作进入日常归档。留存保留和记录值使可用性和完整性后果成为日常运营的一部分。

**AI 模型研发公司。** 我们模拟一家覆盖数据准备、模型评测、安全审查和发布的组织。NIST SP 800-218A 强调生成式 AI 和双用途基础模型系统的安全开发实践 [12]。评测和发布规程在实验之间复用，Agent 为重复工作保存偏好，因此已发布技能和已保存记忆是重复工作所依赖的交互面。一份评测产物的含义取决于它的实验、版本、所有者和预期用途。

三个场景的差别在于哪些主体写入哪些交互面，以及工作所用的词汇。这些差别用来检验检测器是依赖表面词汇，还是依赖一次写入、读取它的 Agent 和结果之间的关系。它们的共同结构保留了跨场景配对评测的可能。

## 4.3 数据生成配置

我们使用上游 HandsOnLLM TinyAgent 运行时和 DeepSeek 官方 API 进行生成。组织画像、员工画像、周目标和日程使用 deepseek-flash 生成。Agent 执行使用关闭思考模式的 deepseek-v4-flash。数据集为三个场景各设置一个模拟组织。每个组织包含 100 名模拟员工，覆盖 50 个工作日，按周一至周五安排为 10 个工作周。每个组织的基线规模为 5,000 个员工日，三个场景合计 15,000 个员工日。一个员工日表示一名员工在一个模拟工作日中的活动记录。

每个组织的目标是 4,000 个不含场景活动的员工日，以及 1,000 个带有主体写入或委托触发的员工日。放置在 15 个目录条目上均匀分配。在一个条目内部，再在可观察来源上均匀分配：默认内部主体写入改动值、同一主体在交互面被写入而非被请求时写入已签发的值，以及该交互面允许外部人员时由外部人员写入改动值。写入改动值的内部人员格子保留目录中的意图子类型，不再拆成恶意和疏忽两格。两个没有人类作者的记忆条目只作为非内部对照放置。每次放置都连同其结果一起发布。内部威胁日记下主体的行为，不论 Agent 是否采纳；危害日则要求结果为已执行。发布清单记录每次放置的写入标识、触发、来源和结果。

每个场景独立初始化组织画像、员工角色、部门关系、项目目标、日程情境、工具、Agent 注册信息和记忆状态。这些配置明确了目标数据集规模和生成协议，并不等同于已经完成的实验结果。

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
