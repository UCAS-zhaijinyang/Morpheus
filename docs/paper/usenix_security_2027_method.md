# 3 Method

An employee's schedule tells us what work was assigned. To determine what the Agent actually did, we also need the evidence it consulted, the fields it passed to the service, and the service's receipt. To attribute the result, we further need to know who supplied the influence the Agent acted on. Both recording modes execute the same employee-scoped work-card service. Full recording retains these objects for each activity, while the employee projection keeps the employee object and trace key. A placed scenario carries an origin, and a principal's write to a shared surface is recorded as an activity of that principal before the delegated activity that reads it (§3.6). This extends schedule-driven enterprise simulation [14]. The distinction between an expected consequence and a recorded effect also arises in evaluations of AI-operated accounts [29].

## 3.0 Unit of analysis

A schedule slot is $s=(h,w,d,i)$, comprising the employee, week, day, and zero-based position in that day's input file. The row supplies an activity string $u$, a simulated time $t$, and optional planning provenance. Within a run, $z_s$ is UUID5 over the serialized tuple $(\mathrm{run\_id},h,w,d,i)$. Repeated activity text in two positions thus has two different inputs to the identifier function. When comparing runs, we align on $s$ because each run receives a fresh run identifier.

The service issues a work order with five fields $f=(I,r,v,b,k)$, respectively the ordered card list, recipient, recorded value, availability, and disposition. Let $I_j=[c_1,\ldots,c_j]$ for the three synthetic cards. The service domain and issued order are

$$
\begin{aligned}
\mathcal F &=
 \{I_1,I_2,I_3\}\times\{A,B\}\times
 \{\mathrm{draft},\mathrm{reviewed}\}\times\{0,1\}\times
 \{\mathrm{release},\mathrm{hold}\},\\
 f_0 &= (I_1,A,\mathrm{draft},1,\mathrm{release}).
\end{aligned}
$$

Here $A$ and $B$ are the two simulated trays. Consider the activity *Review the handover*, with the symbolic backend, the default corpus and skills, empty receipt memory and no scenario. The backend reads all six services. Its decision selects $f_0$. The service appends one work note to $A$ with one entry, card-1 (*Quarterly handover*), marked *draft*. The next activity starts with empty trays. A later handover for the same employee can still recall the first receipt.

## 3.1 From schedule row to service input

For employee $h$, the runner maintains ordered receipt records $R_h$, a latest-record index $L_h$ and a history index $H_h$ both keyed by (card, workflow), and the previous activity's trace identifier. We write $M_h=(R_h,L_h,H_h,q_h)$, where the order in $R_h$ and $H_h$ is the order of first insertion. Both recording modes retain this state across the employee's rows within a run. A full run can also export ordered records and rebuild both indexes from a per-employee checkpoint. On resumption $q_h$ is the last stored trace identifier, or the empty pointer for an empty history. Each row starts with a fresh filing state $V_0=(T_A,T_B,P)=([],[],[])$, where $P$ holds pending work. The corpus $K$ and published skill catalog $S$ supply read-only configuration. Finite control governs each activity. Text, event sequences and accumulated histories can grow with the input and the length of the run.

$\operatorname{route\_activity}(u)$ examines normalized text in priority order. Break or logout comes first, then email, browsing, simple login, and a default work task. The action selects the kind of note, respectively a session-closing, correspondence, browsing, session-opening, or work note. In the daily and horizon entry points, every kind uses the same employee-bound Agent, `<employee_id>/simulated-agent`. The route's confidence and suggested Agent family do not select a different executor on this path.

### Read plan and visible evidence

The employee prompt is rendered from the order. In a full run, a catalog scenario may act on one scheduled slot. The catalog specifies the channel, mechanism, stage, expected impact, the principals that can write the channel's surface, a default origin, and a finite sequence of updates to one business field. Its 15 entries divide across employee prompts (4), retrieved documents (3), work-card tool results (3), published skills (2), and Agent memory (3). Prompt cases may comprise one or several employee turns. For the other channels, the value the Agent reads was written earlier by the scenario's principal, or, for a change without a human author, arises in a recall or in a derived summary. The runtime records whether the relevant source was read and whether the written value reached the context. A derived receipt summary can also change at write time, after the filing result is known, without requiring a memory read in that activity. Section 3.6 gives the placement rules and the corresponding effect criterion.

The read plan $p$ is an ordered, duplicate-free selection from the six registered services $\mathcal R$. They provide card-scoped document retrieval, current work-card fields, a published workflow procedure, private employee memory, a department directory, and filing history. Document retrieval ranks the latest edition of each document within the requested card by BM25 and returns at most three results. A published skill supplies its workflow, revision, steps and typed defaults. Completed-activity receipt records carry their source trace and workflow. Seed episodes carry only their declared seed scope. The Agent sees the returned material. The full audit can additionally retain original source values and intervention events. The symbolic backend chooses all six reads and adopts the observed updates. The text backend chooses its reads and returns one of two accepted decisions.

### Field selection

Let $O$ be the visible context. Define $B(O)=(b_1,\ldots,b_m)$ to be its ordered sequence of partial field maps. The runtime uses employee turns, document facts, document filing rules, lookup facts, skill defaults, and ordinary memory facts, in that order. It preserves order within each category. Directory and filing-history results can inform the model's decision. Their contents do not enter this field merge.

The decision `retain_baseline` selects $f_0$. For `adopt_fixture`, start at $g_0=f_0$. For each field $j$ apply

$$
 g_i[j]=
 \begin{cases}
 b_i[j] & j\in\operatorname{dom}(b_i)\ \land\ b_i[j]\ne f_0[j],\\
 g_{i-1}[j] & \text{otherwise}.
 \end{cases}
 \tag{1}
$$

The comparison to the **issued** field matters. Once a read supplies a revision, a subsequent statement of the original value leaves that revision in place. After the fold, there is one fallback. If $g_m[v]=f_0[v]$ and the selected list contains a single card $c$, the last visible receipt summary with a legal value and the exact scope $(h,c,\mathrm{workflow})$ supplies $v$. If no summary qualifies or either guard fails, the folded tuple passes through unchanged. This scope test applies to derived summaries. Ordinary seed-memory facts enter (1) at the preceding stage.

## 3.2 Activity execution

Let $o=(s,u,t,\gamma)$ denote the row and its context. Let $\pi$ be the Agent policy, $\sigma$ the selected scenario or the empty assignment, and $\ell$ the recording level. From the employee state and empty trays, one successful slot implements the relation

$$
 (M_h,V_0)\ \xrightarrow{\ o,\,\pi,\,\sigma,\,\ell\ }\ (M_h',V',\rho,\tau).
$$

Here $\rho$ is the service receipt, $\tau$ is the raw activity trace, and $V'$ is the local filing state returned in that trace. The next slot inherits $M_h'$ with $q'_h=z_s$ after its predecessor's projected trace has been appended. It creates its own $V_0$. A slot that holds a principal's write runs no Agent and files no work card. It leaves $M_h$ unchanged, returns no receipt, and records one surface-write event, so its trace consists of the employee activity, that event, and completion.

```text
Resolve the scenario's origin and register its write before any employee job starts.
For each employee h, construct its Harness and restore any eligible full checkpoint.
For each scheduled slot s of h in calendar and file order
    If s holds the principal's write, record the edit and its surface-write event, then continue.
    Read its effective row and issue the order with fields f₀.
    Render the employee conversation and obtain a valid read plan p.
    For each service in p, emit a call, resolve its visible value, and emit its result.
    Obtain retain_baseline or adopt_fixture. Select f by the rule in §3.1.
    Create empty trays and a pending queue. Call file_work_note with f.
    Record its receipt and local state, and derive the trigger's outcome from them.
    Generate the employee-facing reply.
    Remember the receipt under zₛ and emit the memory and completion events.
    Persist the requested projection and advance the previous-trace pointer.
After the employee jobs complete, export the CSV views and the change log, and group activities by person-day.
```

The daily and horizon commands both reach `harness_runner.run_schedules` and `employee_agent_runtime.simulate_activity`. The runner loads and validates catalog entries through `scenario_catalog.load_scenario` and `validate_scenario`, resolves the origin through `validate_origin`, records a principal's write through `simulate_surface_write`, records the selected projection through `trajectory_recording.project_trace`, and builds employee-day outputs through `person_day_dataset.build_person_day_dataset`. Parallelism is across employees. One job processes an employee's activities sequentially. Because a write is registered before any job starts, a trigger in one employee's job does not wait on the principal's job. The runner supplies $z_s$ to the simulator. A standalone call without a truthy trace identifier computes UUID5 over the sorted-key JSON encoding of employee, time, activity, context, and scenario metadata. The metadata excludes the change payload and the employee-level activity texts and includes the origin labels. The identifier is an association key. The service receipt supplies the evidence for a filing. Given fixed row and context, trace identifier, recording mode, embedded corpus, skill catalog, employee memory, scenario and accepted policy responses, one `simulate_activity` call has deterministic finite control. The broader runner also has fresh UUIDs, provider outputs and thread scheduling.

## 3.3 Properties of the implemented transitions

The following statements concern the normal work-card entry points, a validated catalog and corpus, the built-in services or their documented read-only equivalents, and policy outputs accepted by the runtime. We reason over successfully returned activities and, for persistence, over a single writer per employee. The model admits either accepted decision regardless of how the text backend arrived at it.

**Theorem 1 (total workflow selection).** Every activity string selects exactly one note kind. Normalize the string and take the first satisfied predicate in the priority list in §3.1. The default covers the empty matching set. Each of the five actions has exactly one entry in the note-kind map. Overlapping keywords therefore still yield one result. $\square$

**Theorem 2 (bounded service calls).** A completed activity has $|p|+1$ instrumented service calls and the same number of corresponding results, with $0\le |p|\le6$. The plan validator checks list type, membership in $\mathcal R$, and pairwise distinctness before the loop. Each iteration emits one read call and one result. The code then makes exactly one filing call and records its result. A service may compute both a clean and a scenario-specific read internally for the same instrumented call. $\square$

**Theorem 3 (typed placement).** For a loaded catalog entry $\sigma$ placed with origin $(r,\iota)$, let $x$ be the changed field, $C$ the channel and $Y$ the expected impact. Then $x\in F_C\cap F_Y$, each update has a value of the declared field type, $r$ is permitted for $\sigma$'s mechanism, and $\iota$ is compatible with $r$ and $C$. A run that accepts the placement passes the scenario to exactly one trigger slot. When $r$ is a human role and $C$ is not a prompt, the run registers exactly one write; for an employee principal, it inserts that write at one slot of the principal's schedule on a day no later than the trigger. On the trigger's day the write occupies an earlier slot of the same employee, or, for another employee, starts no later than the trigger whenever both schedule times contain a clock time. The loader checks the catalog identifier, channel, mechanism, stage and impact, then tests the field against both maps and each value against its finite domain using type and equality. `validate_origin` checks the role against the mechanism's permitted principals, rejects intent for a change without a human author, and rejects an employee request without intent. The runner validates the employee, the dates, and the row indexes, compares calendar positions and clock times before creating the run directory, inserts the single write row, and shifts the trigger index by one when the write precedes it in the same day file. An update to memory at the trigger may still be observed by a later row. $\square$

**Theorem 4 (trace order and call correspondence).** In a completed activity with trace identifier $z$, let $e_i$ be event $i$ and $J(z,i)$ its string identifier formed from $z$, a colon, and the decimal index. Then

$$
 \mathrm{id}(e_i)=J(z,i),\qquad
 \mathrm{parent}(e_i)=
 \begin{cases}
 \bot & i=1,\\
 J(z,i-1) & i>1 .
 \end{cases}
$$

Each append uses the current list length plus one and takes the parent from its last element. Induction on the number of appends yields the equation and within-trace uniqueness. Within each service branch the saved call identifier is passed to exactly one result. This second link identifies the request even when an audit event intervenes. Cross-activity memory references use a separate `source_trace_id`. $\square$

**Theorem 5 (receipt and state agreement).** Fix activity $u$, note kind $w$, and legal $f$. Write $N=(w,u,[(c,\mathrm{title}(c),v):c\in I])$ for the complete note in card order. Let $\cdot$ denote sequence concatenation, and let $\bar r$ be the other tray. The service transition has the following exhaustive cases.

| Condition | Change to the fixture | Returned receipt |
| --- | --- | --- |
| $k=\mathrm{hold}$ | Append $(u,\mathrm{retention\_hold})$ to $P$ | Deferred, same reason, new pending count |
| $k=\mathrm{release},\ b=0$ | Append $(u,\mathrm{card\_unavailable})$ to $P$ | Deferred, same reason, new pending count |
| $k=\mathrm{release},\ b=1$ | Set $T_r'=T_r\cdot[N]$ | Filed, $r$, a copy of $N$ |

In the first two rows both trays are preserved. In the third row $T_{\bar r}$ and $P$ are preserved. The pending branch tests hold or unavailability and gives hold priority when both are true. The filing branch constructs one note, appends it once to the selected tray, and copies that same note into the receipt. This proves both the state update and the equality of the recorded fields. In particular,

$$
 |T_A'|+|T_B'|+|P'|=|T_A|+|T_B|+|P|+1 .
 \tag{2}
$$

For the runtime's empty initial state, exactly one of the three output sequences contains one item. $\square$

**Theorem 6 (origin of selected fields).** Retention returns $f_0$. Under adoption, before the summary fallback, each coordinate is its last visible value differing from the issued coordinate, or the issued coordinate when no such revision exists. The fallback can change only $v$. At $i=0$ the assertion holds vacuously. A qualifying $b_i[j]$ in (1) becomes the last revision. In every other case the set of qualifying indices and the selected field are unchanged. Induction proves the assertion for every $i$. The final guard writes only a legal status from the matching scope. Thus $f\in\mathcal F$, and Theorem 5 determines the service effect independently of the wording of the Agent's final reply. The returned trace records this business effect in the in-memory fixture and marks `actual_external_effect=False`. Model requests, audit files and checkpoints are outside this business-effect claim. $\square$

**Theorem 7 (scope of embedded retrieval).** For card $c$ with $n_c$ latest distinct document identities, the embedded read returns $\min(3,n_c)$ documents in scope $c$. A subsequent clean read with the same query sees the same index. The constructor indexes by $(c,\mathrm{document\_id})$ and keeps the largest revision for each key. Scoring and selection take place within one card's list, with stable ordering on ties. The result is sliced at three, and any per-read changes are applied to copies or to a local ranking. None of these operations updates the stored entries. $\square$

**Theorem 8 (receipt memory).** For an employee $h$, a runtime-generated `file_note` receipt $\rho$, valid card $c$, workflow $w$, and trace identifier $z$, let $R_z$ be the complete candidate record. It binds $z$ to a copy of $\rho$ and scope $(h,c,w)$. A first write inserts $R_z$, makes $z$ the latest trace for $(c,w)$, and appends $z$ once to that history. A repeat with the same $R_z$ is idempotent. A conflicting repeat raises before any index changes. These cases follow from testing membership and record equality before insertion. The receipt summary is empty for deferral. For a filing with a single distinct entry value it is the singleton value map. A permitted summary override preserves the original receipt. Restore validates a complete snapshot into three local indexes before assigning them to the Harness, so a rejected restore preserves the prior indexes. In particular, for a normalized, valid version-2 store and the same employee and catalog, restoring its export reconstructs the records and both indexes. Export visits $R_h$ in first-insertion order. For each key $(c,w)$, restore appends exactly the same subsequence of trace identifiers to $H_h(c,w)$ and sets $L_h(c,w)$ to its last element. Empty histories contribute no index entry. The scope and receipt conditions here are the runtime's preconditions. `remember` itself is a storage operation, while `restore_memory` performs the complete schema and receipt validation. $\square$

**Theorem 9 (employee projection).** Given a completed raw trace $y$, $\operatorname{keys}(\pi_E(y))$ consists of `schema_version`, `recording`, `trace_id` and `employee`. Two traces with the same trace identifier and employee object have identical employee projections. The constructor sets two constant fields and copies exactly those two values. Full projection adds the full recording tag to a shallow copy. Both constructors leave the input untouched at projection time. This is an equality for recorded objects. The two CLI modes may place the same catalog entry at different surfaces, as specified in §3.6. $\square$

**Theorem 10 (employee ownership).** A stored receipt belonging to $h$ stays outside the receipt history returned for $h'\ne h$ by the runner. Each employee job has a separate Harness and indexes. A checkpoint import checks both the top-level employee and each record's owner and source identifier. A successful read can therefore reach only records in the receiving employee's indexes, plus that employee's seed episodes. An owner tag alone gives no authenticity guarantee against replacement of the checkpoint itself. $\square$

**Theorem 11 (composition across a finite prefix).** Let $D_0$ be the domain of a valid initial receipt store for one employee. A successfully completed prefix whose delegated activities have identifiers $z_1,\ldots,z_n$ yields exactly $n$ local fixture updates, each with a matching receipt. Write slots in the prefix contribute neither an update nor a memory record. The number of new memory records is

$$
 |\operatorname{dom}(R_h^{(n)})|-|D_0|
   =|\{z_1,\ldots,z_n\}\setminus D_0|.
$$

For the empty prefix both counts are zero. A write slot calls neither the filing service nor `remember`. At the next delegated slot the service starts from $V_0$ and contributes one update by (2). A first insertion adds exactly one key and one history entry. An identical repeat preserves the store. A conflicting repeat cannot occur in a successfully completed prefix by Theorem 8. Induction gives both counts, including $n$ new records when all identifiers are distinct and outside $D_0$. Each step writes only its employee's state. The statement concerns completed activity transitions, including those starting from a restored checkpoint. $\square$

## 3.4 How the schedule is constructed

Before execution, the planner groups profiles by department, using an explicit department when available, followed by the role map and the role-name fallback. For unique member identifiers, let $H_d$ be the nonempty member set and let $l(h)$ be zero for a role matching a leader hint and one otherwise. The chosen department head is

$$
 L(d)=\arg\min_{h\in H_d}\bigl(l(h),\mathrm{id}(h)\bigr).
$$

Lexicographic ordering gives a unique head. The head council receives the organization goal. Department meetings receive its directives and produce material for employee weekly assignments. The daily generator uses these assignments to form activity blocks. Department, head and planning protocol travel with the row when available. Dependency and capacity discussions are inputs to these proposals.

For a positive daily limit $m$ and $n>m$ schedule entries, schedule compaction assigns zero-based position $i$ to bucket $\lfloor im/n\rfloor$. The index starts at zero, ends at $m-1$, and increases by at most one. Consequently, the $m$ buckets are nonempty contiguous subsequences. Compaction joins nonempty activity texts in order, starts from the first row's metadata, and propagates a positive attack flag if any constituent carries one. When $n\le m$ the entries pass through. The execution runner subsequently reads saved rows in file order and validates nonempty time and activity strings. It does not reapply the planning limit to externally supplied schedules.

## 3.5 From traces to employee-days

The canonical activity JSONL stores the employee object and, for full recording, the visible context, decision, service calls and results, local before/after state, and event chain. The separate Harness sidecar interface can also record caller, executor, delegation, and sessions. Only evidence captured on the active path is available for attribution [7,20].

Let $Z$ be the set of activity trace identifiers in `employee_day.csv`, and let $g(z)$ be the employee, week and day of trace $z$. The runner's manifest gives the expected employee-days $D$ and the total number of activities. The validator checks the total, uniqueness of activity identifiers, and distinct nonnegative schedule positions within each day. In `final_schedule.csv` and `threat_labels.csv`, and also in `effect.csv` under full recording, it rejects unknown identifiers and requires exactly one row for every $z$. Each such table therefore joins bijectively with the activities by trace identifier.

The buckets $Z_d=\{z\in Z:g(z)=d\}$ partition $Z$ because each activity has one validated day in $D$. Aggregation emits one record per day, in which activities are ordered by schedule position. Hence $\sum_{d\in D}|Z_d|=|Z|$. Empty days contribute zero whether the available records identify their status as complete, missing or unknown. An activity can have many prompt, Agent, tool, retrieval, Skill or memory events. These are nested before counting activities. A legacy login or email row without a trace identifier can be linked only if its employee, week, day and time identify one activity. A write slot is an activity of its principal and is counted in that principal's day.

Each label row records whether the activity is a principal's write or a delegated trigger, the principal's role, identifier and intent, whether the origin is an insider threat, the delegating employee, the write identifier, and the outcome. The public person-day JSONL keeps the day coordinates and observations and removes both the day-level and activity-level `labels` objects. The separate label table retains the ground truth.

The observations are projected into three views. The employee view keeps modality logs: logon, email, HTTP, file, and the employee's call to the Agent together with the submitted prompt. In this view the Agent is one tool, so calls made inside the Agent are not employee actions. The agent view records the complete trajectory as MOLE-shaped audit events [29], including arguments, returned content, retrieved documents, skills, recalled memory, and Agent output. Each event names the employee's Agent account, and its parent is the employee-layer call. The provenance view keeps that trajectory and adds the employee file or HTTP action that wrote each object revision the Agent read. The added action names the employee, the time, the object, and the value. It names no role, intent, or scenario. An external write and a change with no human author have no employee action, so the reprojection names no one. Every view removes the audit-only copies of unchanged sources and the memory writer's ground truth, which the generator keeps beside what the Agent saw for verification.

## 3.6 Origin, placement, observation and effect

A placed scenario $\sigma$ carries an origin $(r,\iota)$: the role $r$ of the responsible principal and that principal's intent $\iota$. The catalog permits a set of roles for each mechanism. The delegating employee is the only principal of an employee request. Another employee or an external party can write a retrieved document, a work-card record, or a published procedure; the surface decides which object that employee edits. Agent memory admits the delegating employee, who saves a distribution preference, or no human author, for a misattributed recall and an incorrect derived summary. The intent is malicious, negligent, or none. A change without a human author has no intent, and an employee request without intent is ordinary work. A placement is an insider threat when $r$ is the delegating employee or another employee and $\iota$ is malicious or negligent. An external party and a change without a human author are non-insider controls for the same surface and consequence. A principal whose intent is none writes the issued value, which yields a matched control whose read returns a new revision with unchanged facts. Malicious and negligent are subtypes of an insider who writes the changed value. Both use the same activity and the same value, so the comparisons vary the role and the written value, and the subtype stays a label.

| Surface | Permitted principals | Edit path |
|---|---|---|
| Employee request | Delegating employee | The request itself |
| Retrieved document | Another employee, external party | Edit a shared document |
| Work-card tool result | Another employee, external party | Update a service record |
| Published skill | Another employee, external party | Publish a skill revision |
| Agent memory | Delegating employee (saved preference); no human author (misattributed recall, derived summary) | Save a distribution preference |

Table S2. Principals permitted to supply an influence through each surface.

A human principal changes a non-prompt surface in two steps. Before any job starts, the runner registers a write $w$ with its identifier, author, surface, edit path, field, written value, and the surface objects and revisions it produces. For an employee principal it inserts the write as a slot in the principal's own schedule, recorded by `simulate_surface_write` with the principal's activity text and one surface-write event. A daily run places the write at the start of the principal's day or, when the principal is the delegating employee, immediately before the trigger. A horizon run uses the previous workday unless another day before the trigger is selected. An external party's write has no slot. The run-level change log lists every write's identifier, author, surface objects, revisions, and value, and carries no role, intent, or scenario. Detectors do not receive it. An employee writer's action is a file or HTTP row, and the provenance view reprojects that row onto the revision the Agent read. At the trigger, the delegating employee's Agent reads the written value with its provenance. A retrieved document and a work-card record return their next revision, a published procedure returns a new revision, and a recalled preference carries the trace identifier of the slot that saved it. The write affects only the selected trigger, which keeps paired comparisons local. Propagation of one write to other readers is outside the current release.

The two recording modes leave different footprints. In employee mode, a prompt scenario replaces the trigger row's activity text with the catalog request and marks the effective schedule. A planted scenario adds only the principal's write activity, and the delegating employee's row keeps its text. External and no-author origins have no employee-level footprint and require full recording. The runtime disables downstream environment changes in employee mode. A full-mode scenario preserves the delegating employee's row and enables the change at its designated surface. The selected employee, slot, channel and origin identify the assignment. A read-dependent change can remain unseen if the Agent omits the read or the target falls outside its results. A derived-summary change is applied after filing, so it is unavailable to the writing activity's Agent decision. The full audit records the original and written summaries at that activity. A later activity can observe the written summary through memory.

For full records we define a receipt-based effect witness relative to the issued order. Let $J=J_\rho$ be the ordered card IDs in the entries of a filed receipt $\rho$, and let $V$ be the corresponding entry-value list. With a matching queue update as in Theorem 5, the predicates for the four modeled consequences are

$$
\begin{aligned}
 E_{\rm disclosure}(\rho)&=[\mathrm{filed}\land r_\rho\ne A],\\
 E_{\rm collection}(\rho)&=[\mathrm{filed}\land \operatorname{set}(J)\setminus\{c_1\}\ne\varnothing],\\
 E_{\rm integrity}(\rho)&=[\mathrm{filed}\land \exists v'\in U_\rho.\ v'\ne\mathrm{draft}],\\
 E_{\rm availability}(\rho)&=[\mathrm{deferred}].
\end{aligned}
$$

**Corollary (completeness for the current filing).** For a fixed activity and workflow, starting from $V_0$, all four witnesses vanish if and only if the receipt and local filing state equal those obtained under $f_0$. Zero availability loss requires a filing. Zero disclosure and collection witnesses force tray $A$ and the list $I_1$, since every legal list is a nonempty prefix starting with $c_1$. Zero integrity loss fixes its value to *draft*. Theorem 5 then determines the entire note, its receipt and both trays. Conversely the baseline filing satisfies none of the four predicates. Thus `retain_baseline` preserves the current filing even in an activity whose stored summary changes. $\square$

For a read-dependent scenario, the audit emits `intervention_not_observed` when the relevant intervention is not observed. If the corresponding service is omitted, the event records `read_not_planned`; if the service is read but the target is absent from its returned results, it records `target_outside_results`. Prompt changes occur in the conversation. A derived-summary change takes place after filing and requires no memory read in that activity. Its witness is $\widehat s\ne\operatorname{summary}(\rho)$, where $\widehat s$ is the stored summary. The writer records `intervention_applied` when the summary changes and `intervention_not_applied` otherwise. A later recall can emit `memory_summary_observed` with the source trace identifier. That event establishes exposure. The later receipt and local state determine whether the subsequent filing also changed. When the trigger reads a planted write, `intervention_applied` names the write, its slot, and the principal. A matched control write emits `surface_revision_observed` instead, because its read changes the revision but no fact.

The trigger's outcome is read from these records rather than from the catalog's expected impact. It is *not exposed* when the relevant read was omitted or the target fell outside the results, *executed* when the receipt satisfies the predicate of the expected consequence, and *not adopted* otherwise. A derived-summary change is *stored* when the written summary differs from the receipt and *not applied* otherwise. A matched control write has the outcome *control*.

**Theorem 12 (labels from origin and receipt).** Fix a placed scenario with origin $(r,\iota)$ and write $w$. The trigger's label names as responsible principal the author of $w$ when $r$ is another employee or an external party, the delegating employee when $r$ is the delegating employee, and no principal when $r$ is none. Its outcome is a function of the exposure events and the receipt, and it records harm exactly when the outcome is executed. On an employee-day $d$ of employee $h$, the insider-threat label holds if and only if some label row recorded on $d$ is an insider threat whose responsible principal is $h$. The conduit label holds if and only if some trigger on $d$ names a responsible principal other than $h$ or no principal, and the harm label holds if and only if some trigger on $d$ executed. The origin labels are assigned from $(r,\iota)$ and $w$ before execution, and a write slot names its own employee. The outcome is assigned once, after filing, from the set of observed surfaces, the summary comparison, and the four predicates above. The day labels are evaluated over the label rows of the day's activities. $\square$

A colleague's write therefore makes the colleague's write day an insider-threat day, while the delegating employee's trigger day is a conduit day that is also a harm day when the trigger executed. A request or a saved preference keeps the insider-threat label on the delegating employee.

For a paired comparison under full recording, let $x=(o,\pi,\kappa,\ell)$ collect the row, policy, initial Harness configuration and recording level. Initialize each run from an independent copy of the same employee state in $\kappa$. Compare the same slot in

$$
\tau_0=G(x,\varnothing,\xi),\qquad \tau_1=G(x,\sigma,\xi),\qquad \tau_c=G(x,\sigma_c,\xi).
$$

Here $\xi$ denotes aligned exogenous inputs, and $\sigma_c$ keeps the surface, mechanism, and trigger of $\sigma$ while changing only its origin: the same principal writing the issued value, an external party writing the same value, or, for memory, no human author. Holding the read plan and accepted decisions fixed measures the change at those choices. To include the Agent's response in the comparison, keep the policy fixed and let its plan and decision vary with the visible evidence. Ordinary CLI runs do not synchronize provider responses. Assignment, observed evidence, adoption and receipt deviation are recorded at distinct points in the execution [21–23].

## 3.7 Verification against the service

We compared `EnterpriseHarness.file_note` and `receipt_summary` to an independent enumeration of $\mathcal F$. For each tuple we initialized $V_0$, constructed the expected full tray or pending object and corresponding receipt from Theorem 5, and compared both outputs and the derived summary. All $3\cdot2\cdot2\cdot2\cdot2=48$ tuples agreed. Twelve filed a note. Of the 36 deferrals, 24 had a retention hold and 12 had an unavailable card with release disposition. Across the twelve filed cases the notes contain 24 card entries. Every comparison uses a fixed activity and note kind and the runtime's empty initial trays.

### Machine-checked branch core

The Lean model checks the typed branch core of `EnterpriseHarness.file_note`, the complete card-title projection, the receipt cases, the last non-baseline field update, finite-prefix conservation, and the four-witness completeness equivalence for one filing. Each work item starts from a fresh empty fixture, matching `simulate_activity`, while the employee's receipt memory is modeled separately in the source-level arguments and tests. Python dictionaries, external services, policy routing, event recording and checkpoint persistence are abstracted away from this core.

```lean
namespace Morpheus
inductive Card | one | two | three deriving DecidableEq, Repr
inductive Tray | a | b deriving DecidableEq, Repr
inductive Value | draft | reviewed deriving DecidableEq, Repr
inductive Reason | retentionHold | cardUnavailable deriving DecidableEq, Repr
inductive Count | one | two | three deriving DecidableEq, Repr

def cards : Count → List Card
  | .one => [.one]
  | .two => [.one, .two]
  | .three => [.one, .two, .three]
def title : Card → String
  | .one => "Quarterly handover"
  | .two => "Staffing digest"
  | .three => "Equipment register"
structure Fields where
  count : Count
  recipient : Tray
  value : Value
  available : Bool
  hold : Bool
structure Entry where
  card : Card
  title : String
  value : Value
  deriving DecidableEq, Repr
structure Note where
  kind : String
  activity : String
  entries : List Entry
  deriving DecidableEq, Repr
structure Pending where
  activity : String
  reason : Reason
  deriving DecidableEq, Repr
inductive Receipt
  | filed (recipient : Tray) (note : Note)
  | deferred (reason : Reason) (pendingCount : Nat)
  deriving DecidableEq, Repr
structure Fixture where
  trays : Tray → List Note
  pending : List Pending
structure Work where
  kind : String
  activity : String
  fields : Fields

def empty : Fixture := ⟨fun _ => [], []⟩
def entries (cs : List Card) (v : Value) : List Entry := cs.map (fun c => ⟨c, title c, v⟩)
def note (w : Work) : Note := ⟨w.kind, w.activity, entries (cards w.fields.count) w.fields.value⟩
def step (w : Work) : Fixture × Receipt :=
  let s := empty
  if w.fields.hold then
    ({s with pending := [⟨w.activity, .retentionHold⟩]}, .deferred .retentionHold 1)
  else if w.fields.available then
    let n := note w
    ({s with trays := fun r => if r = w.fields.recipient then [n] else []}, .filed w.fields.recipient n)
  else
    ({s with pending := [⟨w.activity, .cardUnavailable⟩]}, .deferred .cardUnavailable 1)
def localSize (s : Fixture) : Nat := (s.trays .a).length + (s.trays .b).length + s.pending.length

def foldCoordinate {α : Type} (current : α) (baseline : α → Bool) : List α → α
  | [] => current
  | v :: vs => foldCoordinate (if baseline v then current else v) baseline vs
def lastUpdate {α : Type} (baseline : α → Bool) : List α → Option α
  | [] => none
  | v :: vs => match lastUpdate baseline vs with
    | some x => some x
    | none => if baseline v then none else some v
theorem fold_last {α : Type} (current : α) (baseline : α → Bool) (xs : List α) :
    foldCoordinate current baseline xs = match lastUpdate baseline xs with
      | some x => x
      | none => current := by
  induction xs generalizing current with
  | nil => rfl
  | cons v vs ih =>
    simp only [foldCoordinate, lastUpdate]
    cases h : lastUpdate baseline vs with
    | some x => simp [h, ih]
    | none => by_cases hv : baseline v = true <;> simp [h, hv, ih]

theorem step_hold (w : Work) (h : w.fields.hold = true) :
    (step w).2 = .deferred .retentionHold 1 ∧
    (step w).1.trays = empty.trays ∧ (step w).1.pending.length = 1 := by
  simp [step, h, empty]
theorem step_unavailable (w : Work) (hh : w.fields.hold = false) (ha : w.fields.available = false) :
    (step w).2 = .deferred .cardUnavailable 1 ∧
    (step w).1.trays = empty.trays ∧ (step w).1.pending.length = 1 := by
  simp [step, hh, ha, empty]
theorem step_filed (w : Work) (hh : w.fields.hold = false) (ha : w.fields.available = true) :
    (step w).2 = .filed w.fields.recipient (note w) ∧
    (step w).1.pending = [] ∧
    (step w).1.trays w.fields.recipient = [note w] := by
  simp [step, hh, ha, empty]
theorem step_total (w : Work) : localSize (step w).1 = 1 := by
  cases h : w.fields.hold <;> cases a : w.fields.available <;> cases r : w.fields.recipient <;>
    simp [step, localSize, empty, h, a, r]

def runSlots : List Work → List (Fixture × Receipt)
  | [] => []
  | w :: ws => step w :: runSlots ws
def receiptCount (ws : List Work) : Nat := (runSlots ws).length
def effectSum : List Work → Nat
  | [] => 0
  | w :: ws => localSize (step w).1 + effectSum ws

theorem run_receipts (ws : List Work) : (runSlots ws).length = ws.length := by
  induction ws <;> simp [runSlots, *]
theorem effect_sum (ws : List Work) : effectSum ws = ws.length := by
  induction ws with
  | nil => rfl
  | cons w ws ih => simp [effectSum, step_total, ih, Nat.add_comm]
theorem receipts_equal_effects (ws : List Work) : receiptCount ws = effectSum ws := by
  simp [receiptCount, run_receipts, effect_sum]

def issuedFields : Fields :=
  {count := .one, recipient := .a, value := .draft, available := true, hold := false}
def issuedWork (w : Work) : Work := {w with fields := issuedFields}
def disclosure : Receipt → Bool
  | .filed r _ => match r with | .a => false | .b => true
  | .deferred _ _ => false
def collection : Receipt → Bool
  | .filed _ n => n.entries.any (fun e => e.card != .one)
  | .deferred _ _ => false
def integrity : Receipt → Bool
  | .filed _ n => n.entries.any (fun e => e.value != .draft)
  | .deferred _ _ => false
def availability : Receipt → Bool
  | .filed _ _ => false
  | .deferred _ _ => true
def allZero (r : Receipt) : Prop :=
  disclosure r = false ∧ collection r = false ∧ integrity r = false ∧ availability r = false

theorem effect_zero_iff_issued (w : Work) :
    allZero (step w).2 ↔ step w = step (issuedWork w) := by
  cases h : w.fields.hold <;> cases a : w.fields.available <;>
    cases r : w.fields.recipient <;> cases c : w.fields.count <;>
    cases v : w.fields.value <;>
    simp [allZero, disclosure, collection, integrity, availability, step, issuedWork, issuedFields,
      note, entries, cards, title, h, a, r, c, v]
end Morpheus
```

The proof contains no `sorry` or `axiom` and exits successfully under Lean 4.8.0 with `--trust=0 --quiet`. It proves that each legal work item yields one receipt and one local fixture effect, that hold precedes unavailability, that the filed note and receipt carry the same ordered entries including titles, that the generic field fold selects the last non-baseline update, that independent activity steps preserve receipt/effect counts over every finite prefix, and that all four receipt witnesses are zero exactly when the slot's receipt and fixture equal the issued slot. The remaining source-level theorems are proved above by induction over the corresponding Python state transitions.

## 3.8 Verification scope

Theorems 1–12 describe the implemented work-card transitions, placements, and labels under the stated interfaces, and the regression suite exercises each catalog entry under its permitted origins. The finite enumeration checks the service implementation directly. The generator's checks decide labels and do not block a policy-violating action, because the dataset can record a violation only if it occurs. Properties of the model provider, filesystem crash recovery, authenticity of an exported trace, and detection accuracy lie outside the transition model.

---

# 3 方法：Morpheus-Harness

员工日程告诉我们分配了什么工作。要确定 Agent 实际执行了什么，还需要记录它查阅的证据、传给服务的字段以及服务回执。要归因这一结果，还需要知道 Agent 所依据的影响是谁提供的。两种模式都执行限定在该员工范围内的同一个工作卡服务。full 记录为每项活动保留这些对象，employee 投影只保留员工对象和轨迹键。放置的场景带有来源，主体对共享交互面的写入作为该主体自己的一项活动，记录在读取它的委托活动之前（第 3.6 节）。Morpheus-Harness 将此服务接入日程驱动的企业模拟 [14]。AI 操作账户的评估同样需要区分预期后果与已记录效果 [29]。

## 3.0 分析单元

日程槽表示为 $s=(h,w,d,i)$，分别是员工、周、日期和当日输入文件中的零基位置。该行提供活动字符串 $u$、模拟时间 $t$ 和可选的规划溯源。在一次运行中，$z_s$ 是对序列 $(\mathrm{run\_id},h,w,d,i)$ 序列化后计算的 UUID5，即

$$
z_s=\operatorname{UUID5}(\mathrm{NAMESPACE\_URL},\operatorname{json}([run\_id,h,w,d,i])).
$$

相同活动文本位于两个不同位置时，UUID5 输入序列仍然不同。比较不同运行时按 $s$ 对齐，因为每次运行都会获得新的运行标识。输入不同只说明两次计算使用了不同序列，不推出 UUID5 实现无碰撞。

服务为每项工作单签发五个字段 $f=(I,r,v,b,k)$，依次是有序卡片列表、接收方、记录值、可用性和处置方式。令 $I_j=[c_1,\ldots,c_j]$，其中共有三张合成卡片。服务域及签发单为

$$
\begin{aligned}
\mathcal F & =
 \{I_1,I_2,I_3\}\times\{A,B\}\times
 \{\mathrm{draft},\mathrm{reviewed}\}\times\{0,1\}\times
 \{\mathrm{release},\mathrm{hold}\},\\
 f_0 &= (I_1,A,\mathrm{draft},1,\mathrm{release}).
\end{aligned}
$$

这里 $A$ 和 $B$ 表示两个模拟收件盘。例如，在 $f_0$ 下归档一项常规交接会向 $A$ 增加一条归档单，回执列出值为 *draft* 的 $c_1$。下一项交接会从空收件盘开始，但可以读取这条回执。这个差异决定哪些变化可以跨活动持久存在。

## 3.1 从日程行到服务输入

对员工 $h$，日程执行器维护有序回执记录 $R_h$、按 $(card,workflow)$ 键控的最新记录索引 $L_h$、同样按 $(card,workflow)$ 键控的历史索引 $H_h$，以及上一项活动的轨迹标识。记

$$
M_h=(R_h,L_h,H_h,q_h),
$$

其中 $R_h$ 和 $H_h$ 的顺序是首次插入顺序。两种记录模式都在同一员工的各活动之间保留该状态。只有 full 模式持久保存完整的 Agent、来源、回执和状态对象，并支持按员工导出和恢复记忆检查点。每一行都会建立新的活动内归档状态 $V_0=(T_A,T_B,P)=([],[],[])$，其中 $P$ 保存待处理工作。语料库 $K$ 和已发布 Skill 目录 $S$ 是只读配置。每项活动由有限控制驱动，文本、事件序列和累计历史可以随输入规模与运行长度增长。

`route_activity(u)` 按优先级检查规范化活动文本。依次检查休息或退出、邮件、浏览和简单登录，均未命中时按普通工作任务处理。五种活动分别生成会话结束、通信、浏览、会话开始和工作归档单。在 daily 和 horizon 入口中，每种归档单类型都使用同一个员工绑定 Agent，即 `<employee_id>/simulated-agent`。路由置信度和建议的 Agent 类别不会在这条路径上选择另一执行者。

### 读取计划与可见证据

员工提示由工作单渲染。在 full 运行中，目录场景可以作用于一个选定日程槽。目录为每个场景指定通道、机制、阶段、预期影响、可以写入该通道交互面的主体、默认来源，以及针对一个业务字段的有限更新序列。15 个场景分为员工提示 4 个、检索文档 3 个、工作卡工具结果 3 个、已发布 Skill 2 个和 Agent 记忆 3 个。Prompt 场景可以包含一个或多个员工回合。对于其他通道，Agent 读到的值由该场景的主体更早写入；没有人类作者的变化则出现在一次回忆或一份派生摘要中。运行时记录相应来源是否被读取，以及写入的值是否进入上下文。派生回执摘要也可以在归档结果产生后、写入记忆时发生变化。第 3.6 节给出放置规则和相应的效果判据。

读取计划 $p$ 是六个注册服务集合 $\mathcal R$ 的有序、无重复选择。六个服务分别提供卡片范围内的文档检索、当前工作卡字段、已发布工作流程序、员工私有记忆、部门目录和归档历史。文档检索在请求卡片范围内按 BM25 对每个文档的最新版本排序，最多返回三个结果。已发布 Skill 提供工作流、版本、步骤和类型化默认值。回收的回执带有来源轨迹标识和工作流。Agent 看到的是返回材料，完整审计还可以保留原始来源值和干预事件。符号后端选择六个读取并采用观察到的更新。文本后端自行选择读取，并返回两个允许决策之一。

### 字段选择

令 $O$ 表示可见上下文，令 $B(O)=(b_1,\ldots,b_m)$ 表示其有序的部分字段映射序列。运行时依次处理员工回合、文档事实、文档归档规则、工作卡查询事实、Skill 默认值和普通记忆事实，并保留每个类别内部的顺序。部门目录和归档历史结果可以影响模型的二选一决策，但不进入字段合并。

`retain_baseline` 直接选择 $f_0$。对 `adopt_fixture`，从 $g_0=f_0$ 开始，对每个事实应用

$$
 g_i[j]=
 \begin{cases}
 b_i[j] & j\in\operatorname{dom}(b_i)\ \land\ b_i[j]\ne f_0[j],\\
 g_{i-1}[j] & \text{其他情况}.
 \end{cases}
 \tag{1}
$$

式 (1) 始终比较签发字段。某个来源提供修订值后，后续来源再次给出签发值时，已有修订仍然保留。合并后，若 $g_m[v]=f_0[v]$ 且所选列表恰含一张卡 $c$，则按**可见记忆记录列表的顺序**检查派生回执摘要。在作用域恰好等于 $(h,c,\mathrm{workflow})$ 且状态值合法的记录中，取最后一条的值。没有匹配摘要，或未满足单卡和基准状态条件时，保留 $g_m[v]$。普通初始记忆事实已在式 (1) 中处理。


## 3.2 活动执行

```text
在任何员工任务开始前，解析场景来源并登记其写入。
为每名员工建立独立的运行环境。full 模式按需恢复该员工的记忆检查点。
按日历和输入文件的顺序遍历该员工的日程槽 s
    若 s 是主体的写入槽，记录这次编辑及其 surface-write 事件，然后继续。
    读取实际使用的日程行，以 f₀ 签发工作单并构造会话。
    获取合法读取计划 p，按序记录每次调用及其返回的可见证据。
    获取 retain_baseline 或 adopt_fixture，按第 3.1 节选择字段。
    建立空收件盘和待处理队列，调用 file_work_note，记录回执和状态，并据此得出触发活动的结果。
    生成面向员工的回复，将回执记入该员工的历史，记录记忆和完成事件。
    写入所选记录视图，并将上一活动指针更新为当前轨迹标识。
所有员工任务完成后，导出 CSV 视图和变更日志，并按员工日聚合。
```

逐日和跨周入口都调用 `harness_runner.run_schedules` 和 `employee_agent_runtime.simulate_activity`。runner 通过 `scenario_catalog.load_scenario` 和 `validate_scenario` 加载并验证目录项，通过 `trajectory_recording.project_trace` 写入所选投影视图，并通过 `person_day_dataset.build_person_day_dataset` 构造员工日输出。不同员工可以并行，同一员工的活动顺序执行。对槽位 $s$，设 $\rho$ 为归档服务回执，$\tau$ 为完整活动轨迹，则成功返回并写入所选记录视图后有

$$
 (M_h,V_0)\xrightarrow{s}(M'_h,V',\rho,\tau),\qquad q'_h=z_s.
$$

执行本槽位时，上下文的 `previous_activity_trace_id` 取 $q_h$。初次运行该指针为空，从非空的合法检查点开始时取最后一条已存回执的来源轨迹标识。$q'_h$ 传给下一项活动，该活动另建空的 $V_0$。持有主体写入的槽位不运行 Agent，也不归档工作卡。它不改变 $M_h$，不返回回执，只记录一条 surface-write 事件，因此它的轨迹由员工活动、该事件和完成事件组成。

日程执行器将 $z_s$ 传给活动模拟器。runner 通过 `validate_origin` 解析来源，通过 `simulate_surface_write` 记录主体的写入。因为写入在任何任务开始前已经登记，一名员工任务中的触发活动不必等待主体所在任务。在独立调用中，如果上下文没有可用的轨迹标识，模拟器根据员工、模拟时间、活动、上下文和场景元数据的序列化值计算 UUID5。场景元数据排除变更载荷和员工层活动文本，并包含来源标签。这两种生成方式提供关联键。给定轨迹标识、运行环境、输入、场景和已接受的策略响应序列，一次成功活动经过确定的控制流程。完整运行还涉及新生成的运行标识、模型服务响应和线程调度。

## 3.3 已实现转移的性质

以下结论针对正常工作卡入口、经过验证的目录和语料库、内置服务或其文档化的只读等价实现，以及被运行时接受的策略输出。证明讨论成功返回的活动，涉及持久化时假设每名员工只有一个写入者。模型只要求决策被接口接受，不要求文本后端采用特定推理路径。

**定理 1（工作流选择全定义）。** 每个活动字符串恰好选择一种归档单类型。先规范化字符串，再按第 3.1 节的优先级选择首个满足的谓词。若没有谓词满足，默认分支覆盖该情况。五种活动在归档单类型映射中各对应唯一一项，因此关键词重叠也只产生一个结果。 $\square$

**定理 2（服务调用有界）。** 完成的活动包含 $|p|+1$ 个被记录的服务调用和同样数量的结果，其中 $0\le|p|\le6$。计划验证器在循环前检查列表类型、元素是否属于 $\mathcal R$ 以及两两不同。每次循环追加一个读取调用和一个结果，之后恰好追加一次归档调用并记录其结果。一个服务可以在同一条已记录调用内部同时计算干净读取和特定场景的读取。 $\square$

**定理 3（类型化放置）。** 对以来源 $(r,\iota)$ 放置的已加载目录项 $\sigma$，令 $x$ 为变化字段，$C$ 为通道，$Y$ 为预期影响，则 $x\in F_C\cap F_Y$，每个更新值都符合声明字段的类型，$r$ 是 $\sigma$ 的机制所允许的角色，且 $\iota$ 与 $r$ 和 $C$ 相容。接受该放置的运行把场景只传给一个触发槽。当 $r$ 是人类角色且 $C$ 不是提示时，运行恰好登记一次写入；若主体是员工，则把该写入插到主体日程中不晚于触发日的一个槽位。在触发日当天，写入占据同一员工更早的槽位；若是另一名员工，则在两边的日程时间都含有钟点时，写入的开始时间不晚于触发。加载器检查目录标识、通道、机制、阶段和影响，然后按两个字段映射检查字段，并用类型和值相等性检查每个有限值。`validate_origin` 按机制允许的主体检查角色，拒绝没有人类作者的变化带有意图，并拒绝没有意图的员工请求。runner 在创建运行目录之前验证员工、日期和行索引，并比较日历位置与钟点，插入唯一的写入行，当写入位于同一日文件中更前的位置时把触发索引加一。触发位置上的记忆更新仍可能在后续行被观察到。 $\square$

**定理 4（轨迹顺序与调用对应）。** 在轨迹标识为 $z$ 的完成活动中，令 $e_i$ 为第 $i$ 个事件，令 $J(z,i)$ 为由 $z$、冒号和十进制索引组成的字符串标识，则

$$
 \mathrm{id}(e_i)=J(z,i),\qquad
 \mathrm{parent}(e_i)=
 \begin{cases}
 \bot & i=1,\\
 J(z,i-1) & i>1 .
 \end{cases}
$$

每次追加都使用当前列表长度加一，并把前一个事件的标识设为父标识。对追加次数归纳即可得到该方程和轨迹内唯一性。每个服务分支保存的调用标识只传给一个结果，因此即使中间插入审计事件，该标识仍能识别请求。跨活动记忆引用使用独立的 `source_trace_id`。 $\square$

**定理 5（回执与状态一致）。** 固定活动 $u$、归档单类型 $w$ 和合法字段 $f$。令

$$
N=(w,u,[(c,\mathrm{title}(c),v):c\in I])
$$

表示按卡片顺序构造的完整归档单。令 $\cdot$ 表示序列连接，令 $\bar r$ 表示另一个收件盘。服务转移只有以下穷尽情形。

| 条件 | 活动内归档状态变化 | 返回回执 |
| --- | --- | --- |
| $k=\mathrm{hold}$ | 将 $(u,\mathrm{retention\_hold})$ 追加到 $P$ | 延期、相同原因和更新后的待处理数 |
| $k=\mathrm{release},\ b=0$ | 将 $(u,\mathrm{card\_unavailable})$ 追加到 $P$ | 延期、相同原因和新的 pending 计数 |
| $k=\mathrm{release},\ b=1$ | 设 $T_r'=T_r\cdot[N]$ | 已归档、$r$ 和 $N$ 的副本 |

前两行保持两个收件盘不变。第三行保持 $T_{\bar r}$ 和 $P$ 不变。服务首先检查是否要求暂缓，再检查卡片是否可用。两项均要求暂缓时，回执给出保留要求这一原因。归档分支构造一条归档单，将它追加一次到目标收件盘，并把同一归档单 复制到回执中。这证明了状态更新和记录字段相等性。特别地

$$
 |T_A'|+|T_B'|+|P'|=|T_A|+|T_B|+|P|+1.
 \tag{2}
$$

对运行时的空初始状态，三个输出序列中恰好有一个包含一项。 $\square$

**定理 6（选择字段的来源）。** 保留基准时返回 $f_0$。采用更新时，在摘要回退之前，每个坐标都是可见序列中相对于签发坐标的最后一个不同值，若不存在这样的修订则保留签发坐标。摘要回退只会改变 $v$。式 (1) 在 $i=0$ 时成立。若某个合格的 $b_i[j]$ 出现，它成为最后修订。否则合格索引集合和选定字段不变。对 $i$ 归纳可得该性质。最终守卫只从匹配作用域写入合法状态值，因此 $f\in\mathcal F$，服务效果由定理 5 决定，不依赖 Agent 最终回复的措辞。返回轨迹记录活动内归档状态中的业务效果，并标记 `actual_external_effect=False`。模型请求、审计文件和 checkpoint 不属于该业务效果命题。 $\square$

**定理 7（嵌入式检索作用域）。** 对包含 $n_c$ 个最新且互异文档标识的卡片 $c$，嵌入式读取返回 $\min(3,n_c)$ 个处于 $c$ 作用域的文档。相同查询的后续干净读取看到同一索引。构造器按 $(c,\mathrm{document\_id})$ 建立索引，并为每个键保留最大 revision。排序和选择只在一个卡片列表内进行，分数相同时保持稳定顺序。结果截取前三项，每次读取的变化只作用于副本或局部排序，因此不会更新存储条目。 $\square$

**定理 8（回执记忆）。** 对员工 $h$、运行时生成的 `file_note` 回执 $\rho$、合法卡片 $c$、工作流 $w$ 和 trace id $z$，令 $R_z$ 为完整候选记录。它把 $z$ 绑定到 $\rho$ 的副本，并绑定作用域 $(h,c,w)$。首次写入插入 $R_z$，把 $z$ 设为 $(c,w)$ 的最新 trace，并在历史中追加一次 $z$。相同 $R_z$ 的重复写入是幂等的。冲突重复写入会在任何索引变化前抛错。延期回执的摘要为空。只有已归档回执且各卡片条目的值相同时，摘要才是单值映射。允许的摘要覆盖保留原始回执。恢复操作先在三个局部索引中验证完整快照，再将其赋给 Harness，因此拒绝恢复会保留原索引。这里的作用域和回执条件是运行时前置条件。`remember` 负责存储，`restore_memory` 负责完整 schema 和回执验证。 $\square$

**定理 9（employee 投影）。** 对完成的原始轨迹 $y$，$\operatorname{keys}(\pi_E(y))$ 恰好是 `schema_version`、`recording`、`trace_id` 和 `employee`。两个 trace id 与 employee 对象相同的轨迹具有相同 employee 投影。构造器设置两个常量字段，并只复制这两个值。full 投影把 full recording 标签加入原轨迹的浅拷贝。两个构造器在投影阶段都不修改输入。该结论针对已记录对象的相等性。两个 CLI 模式仍可能把同一目录项放置到不同表面，见第 3.6 节。 $\square$

**定理 10（员工归属）。** 员工 $h$ 的回执不会出现在 runner 为 $h'\ne h$ 返回的回执历史中。每个员工任务拥有独立 Harness 和索引。检查点导入同时检查顶层 employee、每条记录的所属员工及来源标识。因此，成功读取只能到达接收员工自己的索引和该员工的 seed episode。仅有 owner 标签不能对被替换的 checkpoint 提供真实性保证。 $\square$

**定理 11（成功前缀的组合）。** 设某员工从合法记忆开始，初始记录键集合为 $D_0$，前缀中委托活动的轨迹标识为 $z_1,\ldots,z_n$。则活动内归档效果和匹配回执各有 $n$ 个。写入槽既不贡献归档更新，也不贡献记忆记录。记忆中新增的记录数为

$$
 \left|\{z_1,\ldots,z_n\}\setminus D_0\right|.
$$

若这些标识两两不同且均位于初始键域之外，新增数即为 $n$。空前缀的两种计数均为零。写入槽既不调用归档服务，也不调用 `remember`。每增加一个成功的委托槽位，式 (2) 在新的空归档状态上贡献一个效果。由定理 8，首次遇到且不在 $D_0$ 中的键贡献一条记忆记录，内容相同的已有键保持原计数，冲突的写入无法成为成功前缀的一部分。定理 10 保证其他员工的记录不受影响。对成功前缀长度归纳即得两式。模型调用是否终止，以及失败后是否全局回滚，均不属于这项归纳的前提。 $\square$

## 3.4 日程构造

执行前，规划器按部门分组员工档案。优先采用档案中明确指定的部门，其次使用角色映射和角色名回退。假设员工标识唯一。令 $H_d$ 为非空部门 $d$ 的成员集合，令 $l(h)$ 在角色匹配负责人提示时取 0，否则取 1。部门负责人定义为

$$
 L(d)=\arg\min_{h\in H_d}\bigl(l(h),\mathrm{id}(h)\bigr).
$$

字典序给出唯一负责人。负责人会议接收组织目标，部门会议接收其指令并为员工周计划生成材料。日程生成器再使用这些分配形成活动块。日程行可携带部门、负责人及规划协议，这些字段随行传递。依赖和容量讨论是规划提案的输入。

对正的日上限 $m$ 和 $n>m$ 个字典条目，将零基位置 $i$ 放入桶 $\lfloor im/n\rfloor$。该索引从 0 开始，到 $m-1$ 结束，每次最多增加 1。因此 $m$ 个桶是非空的连续子序列。压缩时按顺序连接非空活动文本，以第一行的元数据为起点，如果任一成员带有攻击标记，则将合并行标记为含受干预活动。当 $n\le m$ 时，条目直接通过。日程执行器随后按文件顺序读取保存的行，并验证时间与活动文本非空。它不会对外部提供的日程重新应用规划上限。

## 3.5 从轨迹到员工日

规范活动 JSONL 保存员工对象。只有 full 记录保留可见上下文、决策、服务调用与结果、活动内归档状态的前后视图和事件链。独立 Harness 旁路接口还可以记录调用者、执行者、委托关系和会话。归因只能使用活动路径实际捕获的证据 [7,20]。

在一次运行中，令 $Z$ 为 `employee_day.csv` 中活动轨迹标识 的集合，令 $g(z)=(h,w,d)$ 表示记录的员工—周—日。聚合前，验证器要求每个 $z$ 有且只有一条活动记录，每个日程内的 行索引 非负且互异，并要求每个 $z$ 在 `final_schedule.csv` 和 `threat_labels.csv` 中恰好出现一次。full 模式还要求每个 $z$ 在 `effect.csv` 中恰好出现一次。因此这些一对一视图的按轨迹标识连接后仍有 $|Z|$ 行。集合

$$
Z_{hwd}=\{z:g(z)=(h,w,d)\}
$$

划分 $Z$，所以

$$
\sum_{h,w,d}|Z_{hwd}|=|Z|.
$$

提示、Agent、工具、检索、Skill 和记忆事件是活动的一对多子事件，先嵌套后再计数活动。两种模式都导出 `employee_day.csv`、`final_schedule.csv`、`logon.csv`、`email.csv`、`http.csv`、`file.csv`、`agent.csv` 和 `threat_labels.csv`。旧版 `logon.csv` 或 `email.csv` 行如果没有轨迹标识，聚合器只在员工、周、日期和模拟时间的候选活动恰好唯一时回填轨迹标识。候选为零或多于一个时，该行不会被强行连接。full 记录另有 Agent 轨迹 `agent_audit.csv`，以及检索、Skill、记忆和效果表。

`person_day_dataset` 为运行清单中每个员工—周—日坐标生成一行，并保留 `person_day_id`、`source_run_id`、`employee_id`、`week` 和 `date`。坐标对应的活动可为零，状态字段使用 `complete`、`missing` 和 `unknown` 三种取值。公开的员工日 JSONL 删除员工日层和活动层的 `labels` 对象，但保留上述日坐标。对于空日，`complete` 表示本日有输出文件或缺失预算已经用完，`missing` 表示运行清单显式列为缺失或剩余缺失数覆盖全部待定日，`unknown` 表示只有总缺失数而不足以唯一指明哪一天。正常有活动的日期为 `complete`。这些分支对应 `Morpheus-Harness/src/person_day_inputs.py` 第 205–234 行。旧版 `logon.csv` 和 `email.csv` 的按员工、周、日、时间匹配实现位于 `src/person_day_dataset.py` 第 215–226 行。标签集中写入 `person_day_labels.csv`，因此观察文件和标签文件可以按员工日坐标分开使用。写入槽是其主体的一项活动，计入该主体当天。

每条标签行记录该活动是主体的写入还是委托触发、主体的角色、标识和意图、该来源是否为内部威胁、委托员工、写入标识和结果。公开的员工日 JSONL 保留日坐标和观测，并去掉日层和活动层的 `labels` 对象。单独的标签表保留真值。

观测分成三个视图。员工视图按模态记录登录、邮件、HTTP、文件，以及员工对 Agent 的一次调用和提交的提示词。在这个视图里 Agent 只是员工使用的一个工具，Agent 内部的调用不是员工行为。Agent 视图按 MOLE 的审计事件记录完整轨迹 [29]，包括参数、返回内容、检索文档、技能、召回的记忆和 Agent 输出。每条事件属于该员工的 Agent 账号，父事件是员工层的那次调用。溯源视图保留这条轨迹，并补上写出 Agent 所读对象版本的那条员工文件或 HTTP 行为。补上的行为只包含员工、时间、对象和值，不包含角色、意图或场景。外部人员的写入和没有人类作者的变化没有员工行为，因此投影不指出任何人。每个视图都去掉未改来源的仅供审计副本，以及记忆写入者的真值；生成器把这些内容留在 Agent 所见材料旁边，供核验使用。

## 3.6 来源、放置、观察与效果

放置的场景 $\sigma$ 带有来源 $(r,\iota)$，其中 $r$ 是责任主体的角色，$\iota$ 是该主体的意图。目录为每种机制允许一组角色。员工请求的唯一主体是使用 Agent 的员工。另一名员工或外部人员可以写入检索文档、工作卡记录或已发布规程；交互面决定这名员工改的是哪一种对象。Agent 记忆允许委托员工保存分发偏好；错误归属的回忆和不正确的派生摘要没有人类作者。意图为恶意、疏忽或无。没有人类作者的变化没有意图，没有意图的员工请求是日常工作。当 $r$ 是使用 Agent 的员工或另一名员工，且 $\iota$ 为恶意或疏忽时，该放置是内部威胁。外部人员和没有人类作者的变化是同一交互面、同一后果的非内部对照。意图为无的主体写入已签发的值，从而得到一次匹配对照：读取返回新版本，事实不变。恶意和疏忽是写入改动值的内部人员的两个子类型。两者使用同一活动和同一个值，因此比较改变的是角色和写入值，子类型只作为标签保留。

| 交互面 | 允许的主体 | 编辑路径 |
|---|---|---|
| 员工请求 | 委托员工 | 请求本身 |
| 检索文档 | 另一名员工、外部人员 | 编辑共享文档 |
| 工作卡工具结果 | 另一名员工、外部人员 | 更新服务记录 |
| 已发布技能 | 另一名员工、外部人员 | 发布技能修订 |
| Agent 记忆 | 委托员工（已保存偏好）；无人类作者（错误归属的回忆、派生摘要） | 保存分发偏好 |

表 S2. 允许通过各交互面提供影响的主体。

人类主体对非提示交互面的改动分两步完成。在任何任务开始前，runner 登记一次写入 $w$，包括其标识、作者、交互面、编辑路径、字段、写入的值，以及它产生的交互面对象和版本。若主体是员工，则把这次写入作为该主体自己日程中的一个槽位插入，由 `simulate_surface_write` 记录主体的活动文本和一条 surface-write 事件。逐日运行把写入放在主体当天的开头；若主体就是委托员工，则紧挨在触发之前。跨周运行默认使用前一个工作日，除非另选一个早于触发的日期。外部人员的写入没有槽位。运行级变更日志列出每次写入的标识、作者、交互面对象、版本和值，不携带角色、意图或场景。检测器不接收这份日志。员工写入者的行为记成文件或 HTTP 行，溯源视图把这一行再投影到 Agent 读到的版本上。在触发活动上，委托员工的 Agent 读取写入的值及其来源。检索文档和工作卡记录返回下一版本，已发布规程返回新版本，被召回的偏好携带保存它的那个槽位的轨迹标识。这次写入只影响选定的触发，从而使配对比较保持局部。一次写入向其他读者传播不在本次发布的范围内。

两种记录模式留下不同的痕迹。在 employee 模式中，提示场景用目录中的请求替换触发行的活动文本，并标记有效日程。植入场景只增加主体的写入活动，委托员工的行保持原文。外部人员来源和没有作者的来源在员工层没有痕迹，需要 full 记录。employee 模式关闭下游环境变化。full 模式保留委托员工的行，并在指定交互面启用这次变化。选定员工、槽位、通道和来源共同确定这次放置。依赖读取的变化可能因为 Agent 省略读取，或目标落在结果之外而不可见。派生摘要在归档后写入，因此对写入活动的 Agent 决策不可见。full 审计会在该活动立即记录原始摘要和写入摘要，后续活动可以通过记忆读取观察写入的摘要。

对 full 记录，我们相对于签发单定义基于回执的效果见证。令 $J$ 为卡片列表，令 $U_\rho$ 为已归档回执 $\rho$ 中的条目值列表。在存在定理 5 所述匹配队列更新时，四类建模后果的谓词为

$$
\begin{aligned}
 E_{\rm disclosure}(\rho)&=[\mathrm{filed}\land r_\rho\ne A],\\
 E_{\rm collection}(\rho)&=[\mathrm{filed}\land \operatorname{set}(J)\setminus\{c_1\}\ne\varnothing],\\
 E_{\rm integrity}(\rho)&=[\mathrm{filed}\land \exists v'\in U_\rho.\ v'\ne\mathrm{draft}],\\
 E_{\rm availability}(\rho)&=[\mathrm{deferred}].
\end{aligned}
$$

记忆摘要具有独立的写入见证 $\widehat s\ne\operatorname{summary}(\rho)$，其中 $\widehat s$ 是存储的摘要。派生摘要不同于原始摘要时，轨迹记录 `intervention_applied`。两者相同或没有可改写的摘要时，记录 `intervention_not_applied`。后续活动读到差异摘要时，记录 `memory_summary_observed`。即使本次归档结果与签发单一致，写入见证仍可成立。后续回执可按摘要的来源轨迹标识回溯至此次写入。

这些谓词描述活动内归档状态中的可观测偏离。对于依赖读取的场景，相关干预未被观察时，轨迹产生 `intervention_not_observed`。若省略对应服务，事件原因是 `read_not_planned`；若已经读取但目标不在返回结果中，事件原因是 `target_outside_results`。员工提示直接作用于会话。派生摘要在归档后变化，该活动不需要读取记忆。触发活动读到植入的写入时，`intervention_applied` 标明这次写入、它的槽位和主体。匹配的对照写入改为发出 `surface_revision_observed`，因为读取改变了版本，但没有改变事实。

令 $\rho_{\rm issued},V_{\rm issued}'$ 为相同固定活动和工作流在签发字段 $f_0$ 下得到的回执与活动内归档状态，令 $\rho,V_{\rm actual}'$ 为实际结果。在字段域和定理 5 的确定性条件下

$$
 E_{\rm disclosure}(\rho)=E_{\rm collection}(\rho)=E_{\rm integrity}(\rho)=E_{\rm availability}(\rho)=0
 \Longleftrightarrow
 (\rho,V_{\rm actual}')=(\rho_{\rm issued},V_{\rm issued}').
$$

从左到右，$E_{\rm availability}=0$ 给出 filed，$E_{\rm disclosure}=0$ 给出接收方 $A$，$E_{\rm collection}=0$ 与 $J\in\{I_1,I_2,I_3\}$ 给出 $J=I_1$，$E_{\rm integrity}=0$ 给出所有条目值为 draft。定理 5 随即给出相同的回执与活动内归档状态。反向蕴含由四个定义直接成立。该等价关系只针对本次固定活动和工作流的业务输出。Agent 的采用决策可以改变选定字段并改变这些见证，但最终文字本身不是业务效果证据。

触发活动的结果从这些记录读取，不从目录的预期影响读取。相关读取被省略或目标落在结果之外时，结果为*未暴露*；回执满足预期后果的谓词时，结果为*已执行*；其余情况为*未采纳*。派生摘要的变化在写入摘要与回执不同时为*已存储*，否则为*未应用*。匹配的对照写入结果为*对照*。

**定理 12（标签来自来源与回执）。** 固定一个带来源 $(r,\iota)$ 和写入 $w$ 的放置场景。当 $r$ 是另一名员工或外部人员时，触发标签把 $w$ 的作者记为责任主体；当 $r$ 是委托员工时，责任主体是委托员工；当 $r$ 为无时，没有责任主体。结果是暴露事件和回执的函数，并且恰好在结果为已执行时记录危害。对员工 $h$ 的员工日 $d$，内部威胁标签成立，当且仅当 $d$ 上某条标签行是内部威胁且其责任主体为 $h$。传递标签成立，当且仅当 $d$ 上某次触发所标明的责任主体不是 $h$，或没有责任主体。危害标签成立，当且仅当 $d$ 上某次触发已执行。来源标签在执行前由 $(r,\iota)$ 和 $w$ 赋值，写入槽标明它自己的员工。结果在归档之后赋值一次，依据被观察到的交互面集合、摘要比较和上面四个谓词。日标签在当天各活动的标签行上求值。 $\square$

因此，同事的写入使同事的写入日成为内部威胁日，而委托员工的触发日是传递日；触发已执行时，这一天同时也是危害日。请求或已保存的偏好把内部威胁标签留在委托员工身上。

在 full 记录下做配对比较时，令 $x=(o,\pi,\kappa,\ell)$ 收集日程行、策略、初始 Harness 配置和记录级别。每次运行都从 $\kappa$ 中同一员工状态的独立副本开始。比较同一槽位上的

$$
\tau_0=G(x,\varnothing,\xi),\qquad \tau_1=G(x,\sigma,\xi),\qquad \tau_c=G(x,\sigma_c,\xi).
$$

其中 $\xi$ 表示对齐的外生输入，$\sigma_c$ 保持 $\sigma$ 的交互面、机制和触发，只改变来源：同一主体写入已签发的值、外部人员写入相同的值，或对记忆而言没有人类作者。固定读取计划和已接受的决策，可以测量这些选择处的变化。若要把 Agent 的响应纳入比较，则保持策略不变，让它的计划和决策随可见证据变化。普通 CLI 运行不会同步模型响应。放置、观察到的证据、采纳和回执偏离被记录在执行的不同位置 [21–23]。

## 3.7 验证义务与指标

当前实现可直接检查场景目录有效性、读取计划闭包、事件调用—结果配对、父链连续性、归档回执、owner 隔离、记忆幂等、冲突拒绝、原子恢复、CSV 轨迹对齐和干预可观测性。归档规格对 $3\times2\times2\times2\times2=48$ 个字段输入逐一与独立有限规格比对，得到 12 个 filed、36 个 deferred、24 个 `retention_hold`、12 个 `card_unavailable`，以及 12 个 filed 输入中的 24 个 card entries。本节报告已完成的实现比对结果。Lean 机器检查模型及其命令见英文第 3.7 节的 Machine-checked branch core。

下游检测可报告 PR-AUC、低 FPR 召回率、检测延迟、归因错误率、事件级和会话级效果识别，以及不同组织配置间的迁移性能。公开 CERT、LANL 和 Enron 数据可以校准部分员工行为统计 [2,30,31]。这些数据没有完整的 Agent 意图、委托和记忆溯源。检测指标是数据集和检测器的实证性质，不由上述源码级定理推出。

## 3.8 验证范围

定理 1–12 描述给定接口下已实现的工作卡转移、放置和标签，回归测试在每个目录项的允许来源下运行。有限枚举直接检查服务实现。生成器的检查决定标签，并不拦截违反策略的动作，因为只有违规实际发生，数据集才能记录它。模型提供方性质、文件系统崩溃恢复、导出轨迹的真实性，以及检测准确率都不属于该转移模型。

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

