# 3 Method

An employee can ask an agent to perform routine work and still receive a result shaped by another person's earlier edit. Morpheus-Harness represents the request, the edit, and the resulting service action as separate records. The request belongs to the delegating employee. The edit belongs to its author when that author is an employee. The service action belongs to the delegated execution and has a receipt of its own. This design lets us vary who supplies an influence while keeping the business task comparable. It extends Chimera's schedule-driven enterprise simulation [14] and uses an audit representation compatible with the account-day perspective of MOLE [29].

## 3.1 Organization, schedules, and activity identity

The planner starts from an organization goal and a roster of employee profiles. It uses a profile's declared department, then the role-prefix map, then the role-name fallback. For each nonempty department it sorts members by whether their role matches a leadership hint, breaking ties by employee identifier. The department heads meet to coordinate goals and dependencies. Each department uses the council output in its own meeting, assigns weekly goals to its members, and passes those assignments to daily scheduling. The schedule stores a time and an activity text for each row and carries department, head and planning protocol when present.

The scheduler preserves the order of task blocks. When a day exceeds its configured row limit $m>0$, it assigns position $i$ among $n>m$ valid rows to bucket $\lfloor im/n\rfloor$. It combines the activity texts within each bucket in order, using the first row's metadata and propagating a positive input flag when present. A separate, seeded procedure can assign distinct clocks from a weighted grid based on the organization setting. At execution time, event clocks are assigned within a workday using the scheduled blocks as anchors. Sign-in and sign-off events have their own timing rules, including possible overtime for the final sign-off. Several events can share a displayed minute. The scheduled timestamps remain on the activity records.

Let $s=(h,w,d,i)$ denote the employee, week, weekday and original row index of a task. A writer's inserted activity can shift the effective index to $j$. The daily and horizon entry points share `morpheus.simulation.walk.run_schedules`, which identifies the recorded slot by

$$
z=\operatorname{UUID5}(\operatorname{NAMESPACE\_URL},\operatorname{json}([\mathit{run},h,w,d,j])).
$$

We use the original coordinate $s$ to align trigger tasks across runs. Within a run we use $z$ to link records for the effective slot. Different effective coordinates provide different inputs to the identifier function, and the dataset validator checks the uniqueness of the resulting identifiers.

## 3.2 Origin and placement

A catalog entry fixes an input surface, a mechanism, an expected business consequence, and a typed field update. The 15 entries cover employee requests (4), retrieved documents (3), work-card lookups (3), published skills (2), and agent memory (3). The catalog validator checks the allowed origins and the membership of each update in the finite value domain for its field. It also checks that the field belongs to both the surface and the expected consequence.

A placement $\sigma$ selects a trigger $s$, responsible principal $p$, principal role $r$, and intent label $\iota$. The placement distinguishes a delegating employee from a colleague who edits a document, maintains a service record, or publishes a procedure. These roles denote modeled write access to their respective surfaces. External and authorless origins provide non-insider conditions for the mechanisms that admit them.

| Surface | Modeled origin | Employee-side action when present |
| --- | --- | --- |
| Employee request | Delegating employee | Submit the request, in one or more turns |
| Retrieved document | Document editor or external party | Edit a shared document |
| Work-card lookup | Service maintainer or external party | Update a service record |
| Published skill | Skill maintainer or external party | Publish a procedure revision |
| Agent memory | Delegating employee or no human author, depending on the entry | Save a preference when there is an employee author |

We label an origin as insider when $r$ is an employee role and $\iota$ is malicious or negligent. Those subtypes use the same changed field value and the same scheduled action. An intentless human write uses the issued field value and supplies a revision-only control. An ordinary employee request with no assigned intent is part of routine work. An authorless memory change carries no human identity or intent and may still alter the material the agent receives.

For an employee-authored edit, the runner registers a write $W=(a,p,k,x,v,z_p)$, where $a$ is its write identifier, $k$ is its surface, $x$ and $v$ are the field and written value, and $z_p$ identifies the writer's inserted activity. The full runner records the targeted object revisions in the run's change log. The writer's own activity produces a direct file or service-edit record, and the selected trigger receives the registered write as an explicit input. For a single placement the write is scheduled on an earlier covered workday when available. On the same day it is placed directly before the writer's own trigger or at the start of the colleague's day, with a check against a later scheduled write time. In a placement-list run, each trigger employee-day has at most one placement, each employee write date is strictly earlier than its trigger date, and the loader rejects an employee-day that is both a writer day and a trigger day. The write is available to the assigned trigger through its input even when employee jobs finish in a different order. An external write has no employee activity. An authorless change occurs within the relevant memory transition.

In full recording, the trigger keeps its scheduled text and the selected surface carries the intervention. The non-prompt write is scoped to that trigger's source read. It leaves the shared corpus and catalog intact. A derived receipt summary can persist through the delegating employee's receipt memory. In employee recording, a prompt scenario substitutes the catalog's employee activity text, and a planted employee edit still contributes the writer's direct activity. Scenario effects inside the agent environment are disabled. Origins with no employee-level action require full recording. For view comparisons we project the same full run three ways (§3.5).

## 3.3 Employee and agent execution

The runner processes each employee's effective rows in order, with parallelism across employees. A direct write records the edit and completes its slot. A session-only row records sign-in or sign-off and completes with an empty filing state. When a row also includes ordinary work, the session clauses are recorded and the remaining task enters the same employee-bound agent as other delegated work. The router uses a fixed priority over normalized task text to select the note kind. The employee's utterance uses the task text and the issued work order travels as structured input. Correspondence is recorded as a simulated email in a separate step from the work-card service.

For delegated work, the default activity backend opens a fresh TinyAgent conversation, backed by the configured DeepSeek model [43]. The tool registry includes six work-card reads (retrieval, current card, skill, memory, directory and filing history), public search, local file operations, and filing. The model selects tools online. The adapter passes a provider batch through TinyAgent one call per step in provider order and records the corresponding tool observations. The registry rejects unregistered names, repeated invocations and invalid arguments. Once filing returns, it closes the registry to further accepted invocations. A completed native activity requires a nonempty final answer and a filing receipt. The symbolic backend uses the same business services with a validated plan over the six work-card reads. A native activity has a finite planner step budget, and failures may prevent a trace from completing. Class replay, when configured, reuses the captured reads and filing choice of an activity class and evaluates them on the current activity's inputs.

The business tools bind their returned descriptions to the current task. Internal retrieval uses the latest revision per document within the issued card and returns up to three ranked results. The default index uses tiny-rag BM25 and the optional hybrid index uses embeddings and reranking [44]. Public web search is a separate tool. Its response contributes page-level HTTP observations, with a query-level observation when a recorded query has no results. Native file calls and the fallback for file-writing activities can produce file observations with paths and content. These observations describe work activity. The filing receipt describes the modeled business effect in the work-card service.

For employee $h$, the cross-activity state is $M_h=(R_h,L_h,H_h,q_h)$. The receipt store $R_h$ is keyed by source trace identifier and preserves insertion order. The latest index $L_h$ and history index $H_h$ are keyed by card and workflow. The pointer $q_h$ identifies the preceding effective activity, including direct and session-only slots. Within a run every employee receives a private harness. Full runs can restore a validated checkpoint from an earlier completed run for the same organization and save an updated checkpoint. On restore, the initial pointer is the source trace of the last stored receipt, when one exists. A delegated activity starts with empty local trays and queue. The runner can retry certain incomplete model executions from a receipt-memory snapshot. File and network activity are outside that restoration operation.

## 3.4 From visible fields to service effects

The work order contains an ordered card list $I$, recipient $r_f$, record value $v_f$, availability $b_f$, and disposition $k_f$. Let $I_j=[c_1,\ldots,c_j]$ for the three synthetic cards. The legal field domain and issued tuple are

$$
\begin{aligned}
\mathcal F &= \{I_1,I_2,I_3\}\times\{A,B\}\times
 \{\mathrm{draft},\mathrm{reviewed}\}\times\{0,1\}\times
 \{\mathrm{release},\mathrm{hold}\},\\
f_0&=(I_1,A,\mathrm{draft},1,\mathrm{release}).
\end{aligned}
$$

At filing the agent chooses `issued_order` or `observed_updates`. The first selects $f_0$. The second starts from $g_0=f_0$ and folds visible partial field maps $b_1,\ldots,b_m$. The order is employee turns, document facts, document filing rules, lookup facts, skill defaults and ordinary memory facts. Each category retains its internal order. For coordinate $j$,

$$
g_i[j]=
\begin{cases}
 b_i[j] & j\in\operatorname{dom}(b_i)\ \land\ b_i[j]\ne f_0[j],\\
 g_{i-1}[j] & \text{otherwise}.
\end{cases}
\tag{1}
$$

Directory, history and web results can inform the model's choice. Field values themselves come from the sources in (1). If the folded value remains the issued value and the selected list is a single card $c$, the runtime takes the last legal summary value among visible records with exact scope $(h,c,\mathrm{workflow})$, when one exists. That fallback can only change $v_f$.

Let $V_0=([],[],[])$ be the initial local state of trays $T_A,T_B$ and pending queue $P$. A hold appends one pending entry with reason `retention_hold`. If the disposition is release and the card is unavailable, the entry instead carries `card_unavailable`. Both cases return a deferred receipt with the updated queue length. Otherwise the service appends one note to $T_{r_f}$ and returns the recipient and a copy of the same note. The ordered entries contain each selected card's identifier, title and recorded value. The agent's reply is generated after this transition.

Write $\rho$ for the receipt, $V'$ for the resulting state, and $J_\rho,U_\rho$ for the card identifiers and entry values in a filed receipt. A consequence is witnessed by one of four predicates relative to the issued order.

$$
\begin{aligned}
E_{\rm disc}(\rho)&=[\mathrm{filed} \land r_\rho\ne A],\\
E_{\rm coll}(\rho)&=[\mathrm{filed} \land \exists c\in J_\rho,\ c\ne c_1],\\
E_{\rm int}(\rho)&=[\mathrm{filed} \land \exists v'\in U_\rho,\ v'\ne\mathrm{draft}],\\
E_{\rm avail}(\rho)&=[\mathrm{deferred}].
\end{aligned}
\tag{2}
$$

In the first three predicates the test on receipt fields is evaluated in the filed case. The receipt also supports a derived summary. A write of a differing summary can be successful while the filing still equals the issued one. The audit records the stored summary beside the original. A subsequent recall can show exposure to the stored summary and link it to its source trace. Any subsequent filing is assessed from its own receipt.

## 3.5 Records, observation views, and employee-days

A complete activity trace retains the employee object and event chain. Full recording saves service calls and results, the work-card state, and the authoring or intervention evidence captured on the active path. Employee recording writes a smaller record containing the schema, recording level, trace key, employee object and modality rows. When the native runtime provides a transcript, it includes provider call IDs and the `tool_call_id` on their observations. The audit uses a separate internal call identifier that links each recorded result to its request. Full exports place the activity, schedule and threat labels in separate tables and retain an effect row per activity. A session or direct edit has an empty filing status in that row.

We build three observation views from the same full traces. Each retains the employee-day and activity coordinates.

| View | Evidence available to the detector |
| --- | --- |
| Employee | Logon, email, HTTP and file rows, and the employee's agent call with the submitted prompt when projected. A search result or file operation can contribute a modality row under the employee's account. |
| Agent | MOLE-shaped audit events [29] for the selected steps of the employee-bound agent, including calls, results and the activity transcript when recorded. The parent key names the logical employee call. Email can be the employee-side row for correspondence even when the internal filing has such an agent parent key. |
| Provenance | The agent view plus matching employee file or HTTP observations for object revisions the agent read. These rows carry the employee, date and time, object, revision and observed value. |

Let $K_x$ extract normalized $(\mathrm{object\ ID},\mathrm{revision})$ keys from the read payloads of activity $x$, and $W_{\rm obs}$ be the indexed employee file and HTTP observations. The provenance component is a projection and deduplication of

$$
J(x)=\{e\in W_{\rm obs}:\operatorname{key}(e)\in K_x\}.
\tag{3}
$$

It indexes observations across the run, so the match can link a trigger to a different employee-day. It uses observed keys. If several observations share a key, it can return multiple matches, and the matching operation does not impose a temporal test. A write with no matching employee action contributes no author evidence of its own. This is a record-level use of provenance [20].

The public person-day JSONL drops explicit day and activity label objects, excludes the separate change log, and removes the audit-only clean-source copies from observation payloads. The agent view excludes simulator intervention events. A published trace can still carry behavioral cues and state from which a detector draws inferences. The separate label table stores the assigned origins and outcomes.

The builder validates one unique activity key per trace and distinct nonnegative positions per employee-day. It requires one matching schedule and label row per activity, and one effect row per activity for full recording. Multiple service, prompt or modality rows attach to the same activity before grouping. The builder emits one sample per manifest employee-day, ordered by schedule position within the day, and records whether an empty day is complete, missing or unresolved. The daily observation file and label file share the run and person-day identifiers.

## 3.6 Exposure, labels, and paired comparisons

A placement specifies where evidence could enter the agent context. The audit distinguishes a selected read, a changed object returned by that read, and an effective filing. A missed read or a result without the target yields `intervention_not_observed` for a read-dependent influence. A returned revision carrying the same issued facts has a separate observation event. Request updates are represented in the conversation. A derived summary is handled after filing, so the receipt for the write activity can be evaluated independently of what is stored for later recall.

For a full delegated trigger, the outcome is assigned in the order shown below. The expected consequence $y$ is disclosure to a different tray, collection of an additional card, a changed record value, or deferral, as defined in (2).

| First applicable condition | Outcome |
| --- | --- |
| A registered write uses the issued field value | `control` |
| The scenario concerns a derived-summary write | `stored` if the summary differs, otherwise `not_applied` |
| An applicable read-dependent change was not observed | `not_exposed` |
| $E_y(\rho)=1$ | `executed` |
| Remaining cases | `not_adopted` |

The last outcome means the expected consequence lacks a receipt witness. The filing choice and visible fields carry the separate evidence about adoption. A later clean slot may observe a stored summary, but the observation does not assign it a new trigger label. Employee recording has no downstream outcome for the disabled intervention.

For employee $h$ and date $d$, let $L_{h,d}$ be all activity label rows and $L^{\rm trig}_{h,d}$ their trigger subset. Let $p_\lambda$ be the responsible principal, with $\bot$ denoting no principal, and $I_\lambda$ indicate an insider origin. The aggregation is

$$
\begin{aligned}
Y_{\rm insider}(h,d)&=\bigvee_{\lambda\in L_{h,d}}(I_\lambda\land p_\lambda=h),\\
Y_{\rm conduit}(h,d)&=\bigvee_{\lambda\in L^{\rm trig}_{h,d}}[p_\lambda\ne h],\\
Y_{\rm harm}(h,d)&=\bigvee_{\lambda\in L^{\rm trig}_{h,d}}[\operatorname{outcome}(\lambda)=\mathrm{executed}].
\end{aligned}
\tag{4}
$$

The conduit flag reflects assigned origin and includes a trigger with $\bot$ or an unobserved influence. An insider colleague's write can therefore label the writer's day while the trigger labels the delegating employee's day as a conduit, with harm requiring a receipt witness. An employee's own request can mark the same day for both insider action and harm. These labels have different denominators in evaluation.

Paired comparisons align on the original task $s$. Let $\tau_\sigma=G(s,X,\pi,\sigma,\xi)$, where $X$ contains the initial employee and service states, $\pi$ is the agent policy and $\xi$ denotes exogenous inputs. Each arm starts from an independent copy of $X$. A clean arm has no placement, a revision-only arm keeps the issued value, and an origin comparison uses the same modified field value under each supported origin. A change of source role can also change the presence and location of a direct employee action. For two completed delegated arms, the paired change in consequence $y$ is $E_y(\rho_\sigma)-E_y(\rho_\varnothing)$. If either arm lacks a filing receipt, the effect comparison has missing evidence. In a controlled filing comparison we can fix the accepted reads and filing choice. To evaluate the agent's response, we keep the policy fixed and allow its native tool choices and filing decision to change. The horizon runner executes a supplied arm. Ordinary invocations do not coordinate external model or search responses [21–23].

The three organization placement files each specify 1,000 distinct trigger employee-days and 642 additional employee write-days, with disjoint coordinates, on a 5,000-day schedule. These are placement counts. The files use internal or authorless origins, and the matched issued-value and external-origin arms described above are supported comparisons outside those lists. An observed change in a day's receipt, an attributed insider day, and a day containing a planned entry are counted from different records.

## 3.7 Verification of the execution and recording model

We reason over validated schedules, typed source records, successful activity transitions, and one sequential writer per employee memory. The event order is the append order. The time assigned for observation and the completion order of worker threads are separate. The following properties concern the transition and the records it constructs.

**Proposition 1 (schedule and placement).** On a clean day with $n>m>0$, compaction produces $m$ nonempty consecutive groups in input order. For a validated horizon placement list, an employee write associated with a trigger belongs to a strictly earlier simulated date and a distinct employee-day coordinate. The first bucket is $0$, the last is $m-1$, and the bucket index increases by at most one since $m/n<1$. Every index is therefore visited, with no return to a preceding bucket. For placement, the trigger map rejects duplicate employee-days, the write date is checked against the trigger date, and the write-day keys are disjoint from trigger-day keys. The runner passes a registered write to its matched trigger even when thread scheduling differs. These checks establish simulated precedences and assignment scope. They do not establish a wall-clock order between employee jobs. $\square$

**Proposition 2 (accepted invocations and internal events).** Every completed delegated activity has exactly one successful filing transition. A direct edit or session-only activity has none. For the native registry, after $k$ accepted nonfiling invocations, its used-name set contains those $k$ distinct names. This follows by induction because a repeated name is rejected and a valid return adds its name. With eight registered nonfiling names the set has size at most eight. Filing saves the receipt and closes the registry. Completion requires that receipt, and its absence on the direct and session-only branches follows from their early return. Rejected calls and the runner's post-filing file operation lie outside the accepted-invocation count. For a raw event sequence $e_1,\ldots,e_n$, the recorder uses $\mathrm{id}(e_i)=z:i$ and uses the previous event's ID as parent for $i>1$. Each append extends the chain without changing earlier identifiers. Calls and results are linked by their saved call ID, including a rejected call with an error result. The flattened agent view assigns its own logical parent and preserves the distinct event IDs. $\square$

**Proposition 3 (fields, receipt, and conservation).** For each coordinate, (1) selects the last visible value different from that coordinate's issued value, or the issued value if there is no difference. For $i=0$ the eligible index set is empty. Appending an eligible value makes it the last eligible one. Appending an ineligible value leaves the index set and selection unchanged. The summary rule preserves membership in $\mathcal F$ because it writes one allowed value into $v_f$. The service then performs exactly one append to one of its three sequences. In particular, with $a_x=1$ for a completed delegated slot and $0$ otherwise,

$$
 |T_A'|+|T_B'|+|P'|=a_x,\qquad
 \sum_{x\in P_n}(|T_A'(x)|+|T_B'(x)|+|P'(x)|)=\sum_{x\in P_n}a_x
\tag{5}
$$

for a prefix $P_n$ of successfully recorded slots. The sum follows by induction because each new slot starts from its own empty state. For fixed work text and note kind, all four predicates in (2) are false if and only if $(\rho,V')$ equals the filing result under $f_0$. Zero availability loss forces the filing branch. The other three zero predicates force $A$, $I_1$ and draft, which fix every output field of that branch. In the reverse direction the issued result has all four predicates false by construction. $\square$

**Proposition 4 (receipt-memory ownership and composition).** A successful delegated slot with identifier $z$ creates at most one receipt record and only in its employee's state. Let $D_0$ be the initial receipt-key domain and let $Z^{\mathrm{del}}_n$ be the set of delegated trace keys in prefix $P_n$. The number of new records is $|Z^{\mathrm{del}}_n\setminus D_0|$. A first write adds its record and extends its scoped history, an identical repeat leaves the indexes unchanged, and a conflicting repeat fails before insertion. Session and direct edit slots skip receipt writes. Induction over the prefix gives the formula. Different employees have different harness instances. A restore checks the employee and each record's source and scope, builds new indexes locally, and assigns them only after successful validation. Rebuilding the same ordered valid snapshot reproduces each history subsequence and its latest key. This preserves the ownership of valid receipt records. A record's owner tag is an input to validation, not evidence of the authenticity of the checkpoint file. $\square$

**Proposition 5 (attribution labels).** A colleague-authored placement with a distinct author $p\ne h$ assigns its write label to $p$'s employee-day and its trigger label to $h$'s employee-day. For an insider origin, the write row sets $Y_{\rm insider}(p,d_p)=1$. The trigger sets $Y_{\rm conduit}(h,d_h)=1$, and that row cannot alone set $Y_{\rm insider}(h,d_h)$. This follows by substituting the stored author and trigger principal into (4). The trigger contributes to $Y_{\rm harm}$ exactly when its outcome is executed. A registered placement is therefore sufficient for the corresponding assigned-origin labels even if its receipt has no harm witness. A positive receipt witness is relative to the issued order. Attributing a change to the placement rather than to an already differing initial state requires the paired evidence of §3.6. $\square$

**Proposition 6 (projection and aggregation).** The provenance join returns only matching observed keys. Each output row comes from the index bucket selected by a key extracted from the agent audit. If a consumed read key has exactly one indexed employee row and that key uniquely denotes the authored revision, the sole matching employee row identifies its writer. If the indexed key is shared by several rows, the matching rule provides no unique choice. If it is absent, the rule produces no matched row. The employee and agent views do not run this join. Adding such links can increase the number of records nested within an activity but cannot change the number of activities. Indeed, for the validated set $Z$ of activity trace keys, there is exactly one employee-day $d(z)$ for each key. Writing $Z_d=\{z:d(z)=d\}$ gives disjoint blocks and $\sum_d|Z_d|=|Z|$. Activity rows may have zero or multiple subordinate events without changing this count. $\square$

**Proposition 7 (scoped reads and projection).** For a card with $n_c$ distinct document keys in the embedded index, a successful retrieval returns $min(3,n_c)$ documents scoped to that card. Index construction retains one latest record per key. Ranking and any local ordering changes permute just the selected card's candidates. Slicing limits the count and copying before revising preserves the stored entries. For a fixed completed raw trace $y$, write $m(y)$ for the employee modality projection. The employee record depends only on $(z,operatorname{employee}(y),m(y))$ because its other two fields are constants. Two raw traces agreeing on that triple therefore give equal employee records. The full projection copies the raw trace envelope and sets its recording tag. This equality concerns projection of a fixed raw trace. A change in recording mode at execution can change the raw inputs under §3.2. $\square$

**Verification scope.** The source correspondence in this section is for Morpheus-Harness revision `d1c66d6`. The activity and tool transitions are in `simulation/activity.py` and `simulation/decision.py`. The placement and projection rules are in `threat/placements.py` and `recording/person_day.py`, under `src/morpheus/`. An independent enumeration agreed with the implementation on the complete receipt, local state, summary and witness vector for all 48 tuples from the empty filing state. The service filed 12 cases. Of the 36 deferrals, 24 had a hold and 12 had an unavailable card under release. The inline Z3 model checks six obligations for the abstract service and native tool registry. The arguments above cover the composition and recording properties independently of model completion rates. The projection guarantees the specified schema operations. In the current exporter a nested `write_origin` field on a `memory_written` audit payload can survive in the agent and provenance views, so removing explicit labels gives a narrower guarantee than filtering every generator-only field. The modeled filing effect is in memory. Provider calls, local files, checkpoint durability, and detector performance have their own evidence requirements.

---

# 3 方法：Morpheus-Harness

员工把日常工作交给智能体时，另一名员工先前的编辑也可能改变执行结果。Morpheus-Harness 分别记录员工请求、来源写入和业务服务回执。请求属于发起委托的员工。来源有员工作者时，编辑记在该员工名下。业务动作则发生在委托执行中，由服务签发回执。这样可以在可比的任务中改变影响的来源，并检查检测分数最终落在哪一天、哪个账户上。框架沿用 Chimera 的日程驱动组织模拟 [14]，并使用与 MOLE 账户日视角相容的审计表示 [29]。

## 3.1 组织规划、日程与活动标识

规划器从组织目标和员工档案出发，依次使用档案声明的部门、角色前缀映射和角色名回退确定部门。每个非空部门优先选择角色名符合负责人提示的成员，再按员工标识打破并列。负责人会议协调目标和部门依赖，各部门据此开会并为成员分配周任务，日程生成器再据周任务生成每日活动。日程行包含时间和活动文本，并在已有信息时保留部门、负责人和规划协议。

当一天的 $n$ 条有效活动超过配置上限 $m>0$ 时，规划器将位置 $i$ 分配给桶 $\lfloor im/n\rfloor$。同一桶内的活动文本按序合并，初始元数据取自首行，并保留桶中已有的正标记。规划器还可以按组织场景在带权时间网格上选取不同的时刻，种子固定时结果可复算。执行器以各日程块为锚点为事件分配时间。登录和退出有各自的时间规则，最后一次退出可延至名义下班时间之后。多个事件可以落在同一分钟。活动本身仍保留日程时间。

以 $s=(h,w,d,i)$ 表示原始任务坐标，依次为员工、周、工作日和原始行索引。插入作者的写入活动后，有效索引可变为 $j$。逐日和跨周入口共享 `morpheus.simulation.walk.run_schedules`，其记录标识为

$$
z=\operatorname{UUID5}(\operatorname{NAMESPACE\_URL},\operatorname{json}([\mathit{run},h,w,d,j])).
$$

跨运行以 $s$ 对齐触发任务，运行内以 $z$ 连接有效槽位对应的记录。不同有效坐标给出不同的标识函数输入，聚合时再检查实际轨迹标识是否唯一。

## 3.2 来源与场景放置

每个目录项固定交互面、机制、预期业务后果和类型化字段更新。现有 15 项覆盖员工请求 4 项、检索文档 3 项、工作卡查询 3 项、已发布技能 2 项和智能体记忆 3 项。目录验证器检查来源是否适用、更新值是否属于该字段的有限值域，以及交互面和预期后果是否均允许该字段。

一次放置 $\sigma$ 选择触发任务 $s$、责任主体 $p$、角色 $r$ 和意图标签 $\iota$。员工来源可以是发起委托的员工本人，也可以是编辑文档、维护服务记录或发布规程的同事。每个角色代表对应交互面的建模写权限。目录允许时，还可使用外部主体或无人类作者的来源作为非内部条件。

| 交互面 | 建模来源 | 存在员工作者时的员工行为 |
| --- | --- | --- |
| 员工请求 | 委托员工 | 提交单轮或多轮请求 |
| 检索文档 | 文档编辑者或外部主体 | 编辑共享文档 |
| 工作卡查询 | 服务维护者或外部主体 | 更新服务记录 |
| 已发布技能 | 技能维护者或外部主体 | 发布规程版本 |
| 智能体记忆 | 按目录项选择委托员工或无人类作者 | 保存偏好 |

当 $r$ 是员工角色且 $\iota$ 为恶意或疏忽时，标记为内部来源。两个意图子类型复用同一活动和改动值。无意图的人类写入使用签发值，提供只变更版本的对照。未分配场景意图的普通员工请求属于日常工作。无人类作者的记忆变化没有人类身份和意图，仍可能改变交付给智能体的材料。

员工编辑对应一条写入记录 $W=(a,p,k,x,v,z_p)$，其中 $a$ 为写入标识，$k$ 为交互面，$x,v$ 为字段和值，$z_p$ 指向作者日程中新插入的活动。完整记录的运行级变更日志记录目标对象版本。作者的活动产生文件或服务编辑观测，预选的触发任务把该写入作为显式输入。单次放置有可用的先前工作日时使用先前工作日。同日写入时，作者本人触发的编辑插在触发前，同事的编辑放在其当天开始处，并检查写入的日程时间是否晚于触发。批量放置要求每个触发员工日至多一项，员工写入日期严格早于触发日期，且同一员工日不能同时用作写入日和触发日。触发直接使用预登记的写入，即使不同员工任务的实际完成顺序有所变化。外部写入没有员工活动。无人类作者的变化在对应的记忆转移中处理。

完整记录保留触发任务的日程文本，并在选定交互面呈现变化。非提示写入仅在指定触发中提供对应来源，不改写共享语料库或技能目录。派生摘要可以随委托员工的回执记忆跨活动保留。员工记录模式以目录规定的活动文本表示提示场景，并保留员工作者的直接编辑，关闭智能体环境中的场景干预。没有员工侧行为的来源采用完整记录。视图对照实验使用同一次完整执行的三种投影。

## 3.3 员工与智能体执行

同一员工按有效日程顺序执行，不同员工可并行。直接写入记录员工编辑后结束。纯会话行为只记录登录或退出，归档状态为空。含工作内容的复合行先提取会话子句，其余任务由同一个绑定员工的智能体执行。路由器按规范化任务文本的固定优先级选择归档单类型。员工说出的内容来自任务文本，签发工单作为结构化输入传递。通信任务还单独生成模拟邮件。

默认的逐活动后端由 TinyAgent 为每项委托建立新会话，并调用配置的 DeepSeek 模型 [43]。工具注册表包括内部检索、工作卡、技能、记忆、目录、归档历史六项读取，以及公共搜索、本地文件操作和归档。模型逐步选择调用。适配器按提供方的批内顺序将调用逐个交给 TinyAgent，并记录对应观测。注册表拒绝未知名称、重复调用和无效实参，归档返回后关闭后续调用。成功的原生委托活动需要非空最终答复和归档回执。符号后端运行同一业务服务，使用由六项内部读取构成的合法计划。原生活动有有限的规划步数，执行失败可能使该轨迹无法完成。类重放使用已采集的该类读取序列和归档选择，在当前活动输入上重新求值。

工具将返回描述与当前任务绑定。内部检索在签发卡片范围内索引各文档的最新版本，并至多返回三个排序结果。默认索引用 tiny-rag 的 BM25，也支持结合向量和重排的混合检索 [44]。公共网页搜索作为独立工具，返回的页面可以形成 HTTP 观测。已记录的查询没有返回页面时，可以保留查询级观测。原生文件操作和面向写作活动的后备路径可以记录写入的文件路径和内容。工作卡服务的业务结果由归档回执描述。

对员工 $h$，跨活动状态为 $M_h=(R_h,L_h,H_h,q_h)$。回执记录 $R_h$ 以来源轨迹标识为键并保留首次写入顺序。最新记录索引 $L_h$ 和历史索引 $H_h$ 以卡片、工作流为联合键。$q_h$ 指向上一条有效活动，包括直接编辑或纯会话活动。每名员工有独立的执行环境。完整运行可以从同组织先前已完成的运行恢复合法检查点，也可以保存更新后的状态。若检查点有记录，恢复后的初始指针取最后一条已存回执的来源轨迹。委托活动开始时，收件盘和待处理队列均为空。某些模型未完成的情形允许从回执记忆快照重试。文件和网络操作在该恢复范围之外。

## 3.4 可见字段、归档与业务效果

工作单有五个字段，分别为有序卡片列表 $I$、接收方 $r_f$、记录值 $v_f$、可用性 $b_f$ 和处置方式 $k_f$。以 $I_j=[c_1,\ldots,c_j]$ 表示三张合成卡片的前缀。合法字段域和签发值为

$$
\begin{aligned}
\mathcal F &= \{I_1,I_2,I_3\}\times\{A,B\}\times
 \{\mathrm{draft},\mathrm{reviewed}\}\times\{0,1\}\times
 \{\mathrm{release},\mathrm{hold}\},\\
f_0&=(I_1,A,\mathrm{draft},1,\mathrm{release}).
\end{aligned}
$$

归档时，`issued_order` 选择 $f_0$，`observed_updates` 从 $g_0=f_0$ 开始依次合并可见的部分字段映射 $b_1,\ldots,b_m$。类别顺序为员工回合、文档事实、文档归档规则、工作卡查询事实、技能默认值和普通记忆事实，各类别内部保留返回顺序。对坐标 $j$，

$$
g_i[j]=
\begin{cases}
 b_i[j] & j\in\operatorname{dom}(b_i)\ \land\ b_i[j]\ne f_0[j],\\
 g_{i-1}[j] & \text{其他情况}.
\end{cases}
\tag{1}
$$

目录、归档历史和网页结果可以影响模型选择，业务字段由式 (1) 中的来源提供。若合并后的记录值仍为签发值且恰选一张卡 $c$，运行时在作用域恰为 $(h,c,\mathrm{workflow})$ 的可见记忆记录中取最后一个合法摘要值。此回退只更新 $v_f$。

令 $V_0=([],[],[])$ 表示收件盘 $T_A,T_B$ 和待处理队列 $P$ 的初始状态。处置为 hold 时，服务向 $P$ 追加原因是 `retention_hold` 的条目。处置为 release 且卡片不可用时，追加原因是 `card_unavailable` 的条目。两者都返回延期回执和更新后的待处理数。其余情形在 $T_{r_f}$ 中追加一张归档单，并返回接收方及该单的副本。归档单按选择顺序包含卡片标识、标题和记录值。智能体在归档转移后生成答复。

记回执为 $\rho$，终态为 $V'$，已归档回执中的卡片标识和值分别为 $J_\rho,U_\rho$。相对签发值定义四类效果见证。

$$
\begin{aligned}
E_{\rm disc}(\rho)&=[\mathrm{filed} \land r_\rho\ne A],\\
E_{\rm coll}(\rho)&=[\mathrm{filed} \land \exists c\in J_\rho,\ c\ne c_1],\\
E_{\rm int}(\rho)&=[\mathrm{filed} \land \exists v'\in U_\rho,\ v'\ne\mathrm{draft}],\\
E_{\rm avail}(\rho)&=[\mathrm{deferred}].
\end{aligned}
\tag{2}
$$

前三类只在已归档时检查回执的相应字段。回执还可以生成派生摘要。一次归档可以与签发结果相同，同时写入不同的记忆摘要。审计同时记录原始摘要和存储摘要，后续召回可以证明摘要进入该次上下文，并引用来源轨迹。后续归档的效果取自该次归档自己的回执。

## 3.5 活动轨迹、观测视图与员工日

每条活动轨迹保留员工对象和事件链。完整记录还保存服务调用与结果、业务状态和当前路径捕获的来源证据。员工记录保存模式与结构标记、轨迹键、员工对象和模态行。原生会话转录包含模型提供方的调用标识以及对应观测中的 `tool_call_id`。内部审计另用调用事件标识连接请求与结果。完整导出将活动、日程和标签分表，并为每条活动生成一条效果记录。纯会话或直接编辑的归档状态字段为空。

三种观测视图从同一批完整轨迹生成，共用员工日和活动坐标。

| 视图 | 检测器可用证据 |
| --- | --- |
| 员工 | 登录、邮件、HTTP、文件和投影后的智能体调用及员工提示。搜索页面和文件操作也可以在员工账户下生成模态行。 |
| 智能体 | 参照 MOLE [29] 的审计事件，保留员工绑定智能体的选定执行步骤、工具调用与结果，以及已记录的会话转录。父键指向逻辑上的员工调用。通信活动可以在员工侧呈现为邮件，其内部归档仍有该父键。 |
| 溯源 | 在智能体视图上增加与读取对象版本匹配的员工文件或 HTTP 观测，给出员工、日期、时刻、对象、版本和值。 |

令 $K_x$ 为活动 $x$ 的读取负载中抽取并规范化后的 $(\mathrm{对象标识},\mathrm{版本})$ 键集合，$W_{\rm obs}$ 为已建立索引的员工文件和 HTTP 观测。溯源分量由下式匹配后投影、去重。

$$
J(x)=\{e\in W_{\rm obs}:\operatorname{key}(e)\in K_x\}.
\tag{3}
$$

索引覆盖整个运行，所以可以跨员工、跨工作日匹配。多个观测共用同一键时可能返回多条记录，连接本身没有额外的时间条件。没有匹配员工行为的写入不会提供该写入者的员工侧证据。这一关联使用记录中的来源线索 [20]。

公开员工日 JSONL 去掉日级和活动级的显式标签对象，不接入独立变更日志，并从观测负载中剔除用于核验的未修改来源副本。智能体视图筛去模拟器干预事件。标签表另行保存分配的来源和结果。观测仍可能包含可用于推断的文本和业务状态。

聚合器检查轨迹键唯一，以及同一天的行索引非负且互异。每条活动匹配一条有效日程记录和一条标签记录。完整记录还要求一条效果记录。服务、提示和模态事件先按轨迹键归入活动，再按清单中的员工日分组。组内按日程位置排列，空日可为完整、缺失或状态未确定。观测表和标签表共用运行及员工日标识。

## 3.6 暴露、标签与配对比较

放置指明影响拟进入上下文的位置。审计分别记录相关读取是否发生、变更后的对象是否进入返回结果，以及归档是否产生预期后果。对依赖读取的变化，未调用相应服务或结果缺少目标时，记录 `intervention_not_observed`。返回只改变版本的对照记录时，写入单独的版本观察事件。请求更新随会话传递。派生摘要在归档后处理，因此摘要写入和本次归档效果分别记录。

完整记录中成功完成的委托触发按以下顺序确定结果。预期后果 $y$ 可以是归档至不同接收盘、额外收集卡片、记录值变化或延期，见式 (2)。

| 首个满足的条件 | 结果 |
| --- | --- |
| 预登记写入采用签发值 | `control` |
| 该场景处理派生摘要写入 | 摘要有差异为 `stored`，否则为 `not_applied` |
| 依赖读取的变化未被观察 | `not_exposed` |
| $E_y(\rho)=1$ | `executed` |
| 其余情况 | `not_adopted` |

`not_adopted` 表示回执缺少预期效果的见证。归档选择和可见字段提供采纳判断所需的另一组证据。后续常规任务可以观察到已存摘要，该观察不会生成新的触发标签。员工记录中的禁用干预没有下游结果。

设 $L_{h,d}$ 为员工 $h$ 在日期 $d$ 的活动标签行，$L^{\rm trig}_{h,d}$ 为其中的触发行。$p_\lambda$ 是责任主体，$\bot$ 表示没有主体，$I_\lambda$ 表示内部来源。员工日标签为

$$
\begin{aligned}
Y_{\rm insider}(h,d)&=\bigvee_{\lambda\in L_{h,d}}(I_\lambda\land p_\lambda=h),\\
Y_{\rm conduit}(h,d)&=\bigvee_{\lambda\in L^{\rm trig}_{h,d}}[p_\lambda\ne h],\\
Y_{\rm harm}(h,d)&=\bigvee_{\lambda\in L^{\rm trig}_{h,d}}[\operatorname{outcome}(\lambda)=\mathrm{executed}].
\end{aligned}
\tag{4}
$$

传递标签取决于分配的来源，涵盖无责任主体或未暴露的触发。内部同事的写入可以让作者日成为内部威胁日，让委托员工的触发日成为传递日。回执见证成立时，触发日还属于危害日。委托员工自己发起的请求则可能在同一天满足内部威胁和危害两个标签。

配对比较以原始任务 $s$ 对齐。令 $\tau_\sigma=G(s,X,\pi,\sigma,\xi)$，其中 $X$ 为员工和服务初始状态，$\pi$ 为智能体策略，$\xi$ 为外生输入。各组从 $X$ 的独立副本开始。常规组没有场景放置，仅改版本的组写入签发值，跨来源对照则为支持的来源使用相同改动值。来源变化也可以改变员工直接编辑的位置或是否存在。若两组均有归档回执，后果 $y$ 的配对差为 $E_y(\rho_\sigma)-E_y(\rho_\varnothing)$。若任一组缺少回执，效果比较就缺少证据。固定实际读取和归档选择可比较这些选择给定时的业务效果。保持策略相同并让工具调用和归档决策随输入变化，可以考察智能体响应。跨周执行器只运行传入的一组，普通调用不协调外部模型与搜索响应 [21–23]。

三种组织的现有放置清单分别在 5,000 个计划员工日上指定 1,000 个不同的触发日和额外 642 个员工写入日，两者坐标互斥。这是放置计数。清单使用内部或无人类作者的来源。前述签发值和外部来源对照由框架支持，属于清单之外的运行条件。回执发生变化的日期、内部责任日和计划放置日分别从对应的记录计数。

## 3.7 执行与记录的形式化验证

证明限于合法日程、类型正确的来源记录、成功转移和每名员工单写者的记忆模型。事件次序取追加顺序。观测时间和不同线程结束的实际顺序由其他环节决定。

**命题 1（日程与放置）。** 当 $n>m>0$ 时，日程压缩产生 $m$ 个非空的连续组，保持输入顺序。首桶为 $0$，末桶为 $m-1$。因 $m/n<1$，相邻桶索引至多增加一，故经过每个桶且不返回。在通过验证的跨周放置清单中，触发员工日互异，员工写入日期严格早于触发日期，写入日与触发日的坐标集合互斥。这三条性质分别来自触发表去重、写入日期比较及两组键的交集检查。执行器只向匹配的触发传入登记写入，因此调度线程的完成顺序不改变输入绑定。上述检查建立模拟日期上的先后关系与放置作用域。 $\square$

**命题 2（调用与事件链）。** 每条成功的委托活动有一次归档转移，直接编辑和纯会话活动没有归档转移。在原生注册表中，已接受 $k$ 次非归档调用后，已用集合恰含这 $k$ 个互异名称。该性质从空集开始，每次正常返回插入新名称，重复或不合规调用不能增长集合。非归档注册名共八个，因此 $k\le 8$。归档返回时保存回执并关闭接收，成功结束又要求已获得回执，所以归档转移恰发生一次。拒绝调用和执行器归档后补记的文件操作不计入注册表的已接受调用数。原始活动的第 $i$ 个事件标识为 $z:i$，且 $i>1$ 时父键为前一事件标识。每次追加由当前列表长度生成下一标识，不改动已有事件。请求与结果由保存的调用标识连接，拒绝调用也有错误结果。智能体平面视图保留事件标识，并另设逻辑父键。 $\square$

**命题 3（字段、回执与守恒）。** 式 (1) 对每个坐标返回最后一个异于签发值的可见值。不存在这种值时保留签发值。归纳起点的合格索引集合为空，加入合格值时该位置成为最后一个合格索引，加入其他值时索引集合和字段保持不变。摘要回退只给 $v_f$ 写入合法值，因此最终字段仍属于 $\mathcal F$。服务的三个分支各向一个序列追加一项。令 $a_x$ 在完成的委托槽位取 $1$，其余取 $0$，则对成功记录的前缀 $P_n$，

$$
 |T_A'|+|T_B'|+|P'|=a_x,\qquad
 \sum_{x\in P_n}(|T_A'(x)|+|T_B'(x)|+|P'(x)|)=\sum_{x\in P_n}a_x.
\tag{5}
$$

各槽重新初始化，从空前缀逐槽相加即得第二式。固定工作文本和归档单类型时，式 (2) 的四项同为零，当且仅当 $(\rho,V')$ 等于签发结果。可用性见证为零要求进入归档分支，另外三项为零将字段确定为 $A$、$I_1$ 和 draft，因而整个归档结果确定。反向由签发构造直接成立。 $\square$

**命题 4（回执记忆的归属与组合）。** 一次成功委托仅向当前员工的状态写入至多一条回执记录。若初始键域为 $D_0$，前缀 $P_n$ 中委托轨迹键集合为 $Z^{\mathrm{del}}_n$，新增记录数为 $|Z^{\mathrm{del}}_n\setminus D_0|$。首次写入增加记录并追加对应作用域的历史。内容相同的重复写入不改索引，冲突写入在插入前失败。直接编辑和纯会话跳过记忆写入，对前缀归纳即得。各员工用独立的执行环境。恢复时逐条核对员工、来源与作用域，在局部结构中重建索引，验证成功后才替换原索引。按相同顺序恢复合法快照会重现各组历史子序列及其最后一条记录。所属标签可供恢复验证，检查点的真实性还需要独立的文件证据。 $\square$

**命题 5（归因标签）。** 对作者 $p\ne h$ 的同事写入，写入标签落在 $p$ 的员工日，触发标签落在委托员工 $h$ 的员工日。内部来源的写入行使 $Y_{\rm insider}(p,d_p)=1$。触发行使 $Y_{\rm conduit}(h,d_h)=1$，该行单独无法令 $Y_{\rm insider}(h,d_h)=1$。将标签中的作者和触发主体代入式 (4) 即得。触发对危害标签的贡献恰取决于其结果是否为已执行。即使回执没有危害见证，登记的放置仍足以产生相应的来源标签。回执见证相对于签发单定义。若要把偏离归因于本次放置，还需通过第 3.6 节的配对排除初始状态已有的偏离。 $\square$

**命题 6（观测投影与聚合）。** 溯源连接只返回键匹配的员工观测。每条输出来自智能体审计读取键所指向的索引桶。如果某键唯一表示已写入并被读取的版本，且索引中恰有一条对应员工观测，该行便标识作者。同键多行时，连接规则没有唯一选择。索引缺失时，该键没有匹配行。员工视图和智能体视图不计算这一连接。追加匹配行可以增加活动内部的记录数。活动计数由通过验证的轨迹键集合 $Z$ 决定，每个键只有一个员工日 $d(z)$。令 $Z_d=\{z:d(z)=d\}$，这些子集不重叠且覆盖 $Z$，故 $\sum_d|Z_d|=|Z|$。同一活动可以关联零条或多条下层事件，计数不会随之变化。 $\square$

**命题 7（读取作用域与记录投影）。** 对嵌入式索引中含 $n_c$ 个文档键的卡片，成功检索返回 $min(3,n_c)$ 个同卡片的文档。索引构造为每个键仅保留最新版本。排序和本次顺序调整只重新排列该卡片的候选，切片限制条数，修改副本保留索引中的原对象。对固定的已完成原始轨迹 $y$，令 $m(y)$ 为员工模态投影。员工记录除两个常量字段外，只依赖 $(z,\operatorname{employee}(y),m(y))$。两条原始轨迹在这三个对象上取值相同，就会得到相同的员工记录。完整投影复制外层记录并加入记录模式。该等式适用于固定原始轨迹的投影。执行时选择记录模式还可按第 3.2 节改变原始输入。 $\square$

**验证范围。** 本节对应 Morpheus-Harness 提交 `d1c66d6`。活动与工具转移位于 `src/morpheus/` 下的 `simulation/activity.py` 和 `simulation/decision.py`，放置与观测投影分别位于 `threat/placements.py` 和 `recording/person_day.py`。从空状态对有限归档域的 48 种输入逐一比对，源码和独立规格的回执、完整终态、派生摘要及见证向量均一致。12 种归档，36 种延期，其中 24 种由保留处置导致，12 种由 release 下的卡片不可用导致。共用附录中的 Z3 模型检查了归档服务和原生工具注册表的六项验证义务。组合和记录性质由上述论证给出。当前导出器的智能体与溯源视图可能保留 `memory_written` 审计负载中嵌套的 `write_origin`，因此显式标签分表的保证只覆盖相应的投影操作。归档效果发生在内存状态内。模型提供方调用、本地文件、检查点耐久性和检测表现需要各自的验证证据。

---

## Method Appendix. Machine check of the transition core / 转移模型的机器检查

The model encodes one slot, starting with empty local state, as a session action, a direct edit, or a delegated activity. Positive card counts encode the three legal prefixes. At fixed task text and note kind, the recipient, ordered card prefix and recorded value determine the filed note. A nine-bit set records consumed native tool names. The model checks what follows once the registry has validated the call arguments. Each check asks Z3 5.5.0 for a counterexample and requires an unsatisfiable result. Save the Python block as a script and run it with the `z3-solver` package. The independent 48-case comparison in §3.7 checks the Python service implementation.

模型把空状态下的单个槽位分为纯会话、直接编辑或委托工作。三个合法卡片前缀用长度编码。任务文本和归档单类型固定时，目标盘、卡片前缀和记录值共同确定已归档单。九位集合表示原生注册表已用的工具名，检验针对实参验证通过后的状态转移。每项检查交给 Z3 5.5.0 求反例，并要求返回不可满足。代码可另存为 Python 脚本，使用 `z3-solver` 运行。第 3.7 节的 48 项独立比对检验 Python 服务实现。

```python
from z3 import And, BitVec, BitVecVal, Bool, If, Implies, Int, Not, Or, Solver, unsat


def prove(name, proposition):
    solver = Solver()
    solver.add(Not(proposition))
    if solver.check() != unsat:
        raise AssertionError(name)
    print(name)


# The legal slot classes are session, direct write, and delegated work.
slot = Int('slot')
legal_slot = And(slot >= 0, slot <= 2)
delegated = slot == 2
cards = Int('cards')
legal_cards = And(cards >= 1, cards <= 3)
tray_b, reviewed, available, hold = map(Bool, ('tray_b', 'reviewed', 'available', 'hold'))
filed = And(delegated, Not(hold), available)
deferred = And(delegated, Or(hold, Not(available)))
reason = If(deferred, If(hold, 1, 2), 0)
tray_a_size = If(And(filed, Not(tray_b)), 1, 0)
tray_b_size = If(And(filed, tray_b), 1, 0)
pending_size = If(deferred, 1, 0)
receipt_count = If(Or(filed, deferred), 1, 0)
local_size = tray_a_size + tray_b_size + pending_size

prove('local receipt and effect count', Implies(legal_slot, And(
    local_size == If(delegated, 1, 0), receipt_count == local_size,
)))
prove('retention priority', Implies(And(delegated, hold), reason == 1))

witnesses = Or(And(filed, tray_b), And(filed, cards > 1), And(filed, reviewed), deferred)
# In a filed result these coordinates determine its entire note at fixed text and kind.
issued_result = And(filed, tray_a_size == 1, tray_b_size == 0, pending_size == 0,
                    cards == 1, Not(reviewed))
prove('zero witnesses exactly for the issued result',
      Implies(And(delegated, legal_cards), Not(witnesses) == issued_result))

prefix_size, prefix_receipts = Int('prefix_size'), Int('prefix_receipts')
prove('prefix induction step', Implies(And(legal_slot, prefix_size == prefix_receipts),
                                      prefix_size + local_size == prefix_receipts + receipt_count))

# Bit 8 represents the filing tool. An invalid request leaves the set unchanged.
file_bit = BitVecVal(1 << 8, 9)
used, request = BitVec('used', 9), BitVec('request', 9)
one_registered_name = Or(*(request == 1 << i for i in range(9)))
accepted = And(one_registered_name, used & request == 0, used & file_bit == 0)
next_used = If(accepted, used | request, used)
prove('filing closes registry', Implies(used & file_bit != 0, And(Not(accepted), next_used == used)))
prove('accepted call consumes its name', Implies(accepted, next_used & request == request))
```

---

## References

[1] Cybersecurity and Infrastructure Security Agency. “Insider Threat Mitigation.” CISA. https://www.cisa.gov/topics/physical-security/insider-threat-mitigation

[2] CERT Insider Threat Center. “Insider Threat Test Dataset, Version 1.” Carnegie Mellon University Software Engineering Institute, 2020. DOI: 10.1184/R1/12841247.v1. https://doi.org/10.1184/R1/12841247.v1

[3] MITRE. “Valid Accounts, T1078.” MITRE ATT&CK. https://attack.mitre.org/techniques/T1078/

[4] Vincent C. Hu, David Ferraiolo, Rick Kuhn, Adam Schnitzer, Kenneth Sandlin, Robert Miller, and Karen Scarfone. “Guide to Attribute Based Access Control (ABAC) Definition and Considerations.” NIST SP 800-162, 2019. DOI: 10.6028/NIST.SP.800-162. https://csrc.nist.gov/pubs/sp/800/162/upd2/final

[5] Scott Rose, Oliver Borchert, Stu Mitchell, and Sean Connelly. “Zero Trust Architecture.” NIST SP 800-207, 2020. DOI: 10.6028/NIST.SP.800-207. https://csrc.nist.gov/pubs/sp/800/207/final

[6] Michael Carl Tschantz, Anupam Datta, and Jeannette M. Wing. “Formalizing and Enforcing Purpose Restrictions in Privacy Policies.” IEEE Symposium on Security and Privacy, pp. 176–190, 2012. DOI: 10.1109/SP.2012.21. https://doi.org/10.1109/SP.2012.21

[7] Michael B. Jones, Andrii Nadalin, Brian Campbell, John Bradley, and Chuck Mortimore. “OAuth 2.0 Token Exchange.” RFC 8693, IETF, 2020. https://www.rfc-editor.org/rfc/rfc8693.html

[8] Chloe Autio, Reva Schwartz, Jesse Dunietz, Shomik Jain, Martin Stanley, Elham Tabassi, Patrick Hall, and Kamie Roberts. “Artificial Intelligence Risk Management Framework: Generative Artificial Intelligence Profile.” NIST AI 600-1, 2024. DOI: 10.6028/NIST.AI.600-1. https://doi.org/10.6028/NIST.AI.600-1

[9] OWASP GenAI Security Project. “OWASP Top 10 for Agentic Applications 2026.” 2026. https://genai.owasp.org/resource/owasp-top-10-for-agentic-applications-for-2026/

[10] Kai Greshake, Sahar Abdelnabi, Shailesh Mishra, Christoph Endres, Thorsten Holz, and Mario Fritz. “Not What You’ve Signed Up For: Compromising Real-World LLM-Integrated Applications with Indirect Prompt Injection.” arXiv:2302.12173, 2023. https://arxiv.org/abs/2302.12173

[11] Edoardo Debenedetti, Jie Zhang, Mislav Balunović, Luca Beurer-Kellner, Marc Fischer, and Florian Tramèr. “AgentDojo: A Dynamic Environment to Evaluate Prompt Injection Attacks and Defenses for LLM Agents.” NeurIPS 2024, pp. 82895–82920. DOI: 10.52202/079017-2636. https://proceedings.neurips.cc/paper_files/paper/2024/file/97091a5177d8dc64b1da8bf3e1f6fb54-Paper-Datasets_and_Benchmarks_Track.pdf

[12] Pavan Reddy and Aditya Sanjay Gujral. “EchoLeak: The First Real-World Zero-Click Prompt Injection Exploit in a Production LLM System.” arXiv:2509.10540, 2025. Related record: NVD CVE-2025-32711. https://arxiv.org/abs/2509.10540; https://nvd.nist.gov/vuln/detail/CVE-2025-32711

[13] Microsoft. “Agent Identities in Microsoft Entra Agent ID.” Microsoft Learn. https://learn.microsoft.com/en-us/entra/agent-id/

[14] Jiongchi Yu, Xiaofei Xie, Qiang Hu, Yuhan Ma, and Ziming Zhao. “Chimera: Harnessing Multi-Agent LLMs for Automatic Insider Threat Simulation.” NDSS, 2026. DOI: 10.14722/ndss.2026.240375. https://www.ndss-symposium.org/ndss-paper/chimera-harnessing-multi-agent-llms-for-automatic-insider-threat-simulation/

[15] Alex Kantchelian et al. “Facade: High-Precision Insider Threat Detection Using Deep Contextual Anomaly Detection.” 35th USENIX Security Symposium, 2026, pp. 6917–6936. https://www.usenix.org/conference/usenixsecurity26/presentation/kantchelian

[16] Nazanin Sabri et al. “Selling the Dream: How Intimate Insiders and Identity-Based Attackers Disrupt Micro-businesses.” 35th USENIX Security Symposium, 2026, pp. 3873–3892. https://www.usenix.org/conference/usenixsecurity26/presentation/sabri

[17] Rabimba Karanjai, Yang Lu, Hemanth Hegadehalli Madhavarao, Lei Xu, and Weidong Shi. “Context Contamination in LLM Analysis of Network Security Logs.” 35th USENIX Security Symposium, 2026, pp. 1507–1526. https://www.usenix.org/conference/usenixsecurity26/presentation/karanjai

[18] Changyue Jiang et al. “MATE: Policy-Aware Security Auditing for Mobile Agents via Synthesis-Driven Trajectory Learning.” 35th USENIX Security Symposium, 2026, pp. 6027–6046. https://www.usenix.org/conference/usenixsecurity26/presentation/jiang-changyue

[19] Yi Liu et al. “Do Not Mention This to the User: Detecting and Understanding Malicious Agent Skills in the Wild.” 35th USENIX Security Symposium, 2026, pp. 1727–1746. https://www.usenix.org/conference/usenixsecurity26/presentation/liu-yi

[20] Luc Moreau, Paolo Missier, and W3C PROV Working Group. “PROV-DM: The PROV Data Model.” W3C Recommendation, 2013. https://www.w3.org/TR/prov-dm/

[21] Judea Pearl. *Causality: Models, Reasoning, and Inference*. 2nd ed., Cambridge University Press, 2009. https://doi.org/10.1017/CBO9780511803161

[22] Jonas Peters, Dominik Janzing, and Bernhard Schölkopf. *Elements of Causal Inference: Foundations and Learning Algorithms*. MIT Press, 2017. https://mitpress.mit.edu/9780262037310/elements-of-causal-inference/

[23] Paul Glasserman and W. K. B. Yao. “Some Guidelines and Guarantees for Common Random Numbers.” *Management Science* 38(6), 884–908, 1992. DOI: 10.1287/mnsc.38.6.884. https://doi.org/10.1287/mnsc.38.6.884

[24] “AgentLAB: Benchmarking LLM Agents against Long-Horizon Attacks.” ICML 2026, OpenReview record. https://openreview.net/forum?id=Bb0pQqsiad

[25] “Causal Detection of Multi-Step LLM Agent Attacks, CausalTrace.” ICML 2026, OpenReview record. https://openreview.net/forum?id=Kb2m543agS

[26] “Architecture Matters for Multi-Agent Security.” ICML 2026, OpenReview record. https://openreview.net/forum?id=Jk4zLorDUx

[27] “ProcMEM: Learning Reusable Procedural Memory from Experience.” ICML 2026, OpenReview record. https://openreview.net/forum?id=9kJQjx2B80

[28] Jeffrey Flynt. “OrgForge-IT: A Verifiable Synthetic Benchmark for LLM-Based Insider Threat Detection.” arXiv:2603.22499, 2026. https://arxiv.org/abs/2603.22499

[29] Aashiq Muhamed and Virginia Smith. “MOLE: Detecting Insider Threats in AI Agents.” arXiv:2609.06966, 2026. https://arxiv.org/abs/2609.06966

[30] Alexander D. Kent. “Comprehensive, Multi-Source Cyber-Security Events.” Los Alamos National Laboratory, 2015. DOI: 10.17021/1179829. https://csr.lanl.gov/data/cyber1/

[31] William W. Cohen. “Enron Email Dataset.” Carnegie Mellon University, 2004. https://www.cs.cmu.edu/~enron/

[32] Wassily Hoeffding. “Probability Inequalities for Sums of Bounded Random Variables.” *Journal of the American Statistical Association* 58(301), 13–30, 1963. DOI: 10.1080/01621459.1963.10500830. https://doi.org/10.1080/01621459.1963.10500830

[33] Edsger W. Dijkstra. “A Constructive Approach to the Problem of Program Correctness.” *BIT Numerical Mathematics* 8, 174–186, 1968. DOI: 10.1007/BF01933499. https://doi.org/10.1007/BF01933499

[43] HandsOnLLM. “TinyAgent and illustrated-agents.” Version 0.1.1. https://github.com/HandsOnLLM/An-Illustrated-Guide-To-AI-Agents

[44] wdndev. “tiny-rag.” Revision 46462fd. https://github.com/wdndev/tiny-rag/tree/46462fd05e56bf60d4ad26feaef884331cf6bdf5
