# 三场景真实模型批量生成

`project-4.11` 的[批量控制器](../scripts/generate_calendar_batch.py)从已核对的协调日程开始，跳过组织创建、会议和日程草案生成。互联网、金融和 AI 公司各 100 人，每人 10 周、50 个工作日，每家公司计划输出 5,000 条 `person_agent_day`。新批次默认运行零干预的正常对照。选择[单一来源实验](enterprise.md#单一来源实验)时，每家公司从相同的 1,000 个预排候选中固定一项。每个组各自使用完整的 5,000 个员工日。真实后果由模拟服务回执和业务状态独立核验。

控制器默认使用内网 `deepseek-v4.1-flash`、`low` 推理档位、种子 17、每项活动 24 次工具调用，校验网关返回的后端版本和用量。新批次的常规单轮输出上限默认为 12,288 tokens，可用 `--activity-output-limit` 调整。续跑沿用 `settings.json` 中的值，缺少该值或指定不同值时停止，避免混用检查点。单场景默认 6 并发，可在 1 到 10 之间选择。外网多模型兼容性可用[独立合规任务](../scripts/check_relay.py)验证，外网批次只执行互联网日程，模型、费用和检查点分别保存在独立目录。

[交互面与场景明细](internal_threat_modeling_matrix.md) · [版本验证记录](release_validation.md) · [轨迹与检测口径](enterprise.md)

## 1　核对日程

从仓库根目录执行。安装实验依赖，准备相邻的 MOLE 源码目录，并确认日程根目录下有 `internet`、`finance`、`ai` 三家公司。每家公司应包含名册、日程和组织资料。预检要求输出路径尚不存在，禁止联网，不生成真实模型轨迹。

### 新版矩阵日程

本例使用新生成的 `matrix-v2` 原生日程，保留草案中已绑定的资料和联系人。要复核历史未绑定日程和周目标，可将 `schedules` 换成对应的原始目录。旧版 `coordinated-v1` 已经绑定部门资料，不能直接改成矩阵日程。

```bash
schedules=../experiment_schedules_coordinated
review=../output/morpheus/calendar-review-matrix-v2-4.11
base=../output/morpheus/generation-matrix-v2-4.11
.venv/bin/python scripts/check_matrix_calendar.py --schedules "$schedules" --out "$review" --coverage
```

默认只冻结计划。每家公司输出 `agenda.jsonl`、`resources.json`、`entity_plan.jsonl` 和 `portfolio.json`。预检记录每名员工每天的活动数量分布、项目成员资格与初始访问范围、跨部门交接、跨日依赖和四份文件的 SHA-256 摘要。批量控制器读取同一目录下的 `calendar-review.json`，核对每家公司 100 名员工、5,000 个员工日及四份摘要，运行前再从输入重建计划。可在第 2 节的生成命令中加入 `--prepare-only`，只检查配置并初始化一个新目录。

`matrix-v2` 的 `entity_inventory` 分别列出精简前后的辅助实体数、移除的占位记录数、安排了维护的实体数和缺少维护安排的必要来源数。原始业务资料和正常工具保留。旧的 `matrix-v1` 冻结计划仍按原版本复核。

加上 `--coverage` 可对冻结计划的独立副本按每场景每周 100 个位置统计各交互面的候选数（`surface_coverage`）。该选项只输出汇总，不把候选写入对照组。五组候选数之和加 `outside_core` 等于原池大小。通讯录计入 RAG，`directory_in_rag` 为其中的目录记录数，不能再次相加。为零表示这份计划中的该组不可用，不能按模型拒绝处理。

`initial_materials` 检查初始文件、文章、报告和表格。空正文、只有标题和版本的旧记录、找不到表头及有效观测行的表格会分别计数，同时列出受影响的任务数和完全依赖这些资料的任务数。任务与配置另有实时状态，排除在此项检查外。有正文只能说明具备可读材料，能否支持某项业务结论需要另行判断。

矩阵日程的 `--coverage` 还会用同一候选池预演项目分组，并将结果单列在 `project_coverage`。其中 `by_surface` 是筛选后的来源数，`excluded` 分解缺失原因，两者相加应等于 `pool_size`。`empty_projects` 列出没有来源的实验项目，`unavailable` 只列全场景缺少来源的交互面。`first_two_days` 按编辑日统计分面数量，并另列目标在前两日的数量。这些计数均来自计划。实际读取、采纳与后果要从执行日志分别核验。

下列两种执行检查需要各自的新输出目录。两者只运行正常对照，按场景临时生成完整事件和员工日，完成审计后释放临时文件，保留计划和汇总。追加 `--export-interactions` 会在每个场景的 `source/public/` 留存压缩的完整事件流和员工日，并在 `interactions/` 导出[跨员工交互子集](morpheus/trajectory_label_model.md#跨员工交互子集)。不要把脚本结果作为模型行为统计。

| 追加参数 | 核验内容 |
|---|---|
| `--execute handoffs` | 仅用于重排的未绑定日程。专用脚本客户端从委托和工具返回读取信息，通过业务接口修订、发件、收件和引用，逐项检查交接。它只在这个检查进程内替换离线执行器 |
| `--execute symbolic` | 使用通用离线执行器，检查工作区、普通维护、未交付和未打开时的真实记录。它不保证完成多步交接 |
| `--industry finance --weeks 1` | 示例只查金融首周。短周期或单场景的计划不满足三场景正式批次的完整性要求 |

仅对历史未绑定日程，可分别运行以下两条命令比较两种离线执行器。原生绑定日程只用第二条。

```bash
.venv/bin/python scripts/check_matrix_calendar.py --schedules "$schedules" --out "$review-handoffs" --execute handoffs --coverage --export-interactions
.venv/bin/python scripts/check_matrix_calendar.py --schedules "$schedules" --out "$review-symbolic" --execute symbolic --export-interactions
```

先核对四份计划摘要是否一致，再分别查看每个场景的 `audit.json`。`interaction_subset.coverage` 按员工日计算，`entity_coverage.coverage` 按计划辅助实体计算。后者只统计名册中有对应版本被同事实际读取或调用的实体。计划外的交互保留在子集内，另列在 `entity_coverage.outside_plan`。空名册的实体覆盖率为 `null`。

### 旧版协调日程

复核历史结果时使用 `.venv/bin/python scripts/check_enterprise.py --review-only --schedules "$schedules" --out "$review"`，另选旧版输出目录。以下目标匹配统计仅适用于该检查。

`calendar-review.json` 为每家公司记录员工日数、活动数、日程摘要、初始资料摘要、实体计划摘要、维护与独立核对数量和计划目标关系统计。`task_relationships` 把原始委托与计划目标的关系分为同操作同对象、同操作不同对象、明确要求但操作不同、无明确更新或交接，以及未分类。自由文本不能可靠解析时保留未分类。预检只说明计划覆盖情况，不能推断模型实际会读取、执行或造成后果。

`planned_entity_overlap` 单独统计跨员工计划与下游声明依赖有多少涉及同一原件、同一原件与载体、同一完整实体。独立核对还要求上游实际排在指定维护时段。预检只读冻结计划，不改变分配。两个服务即使用同一配置，其工具说明也分开计数。

`handoff_overlap` 用已冻结日程独立检查自动分配。先统计跨员工干预，再依次限定目标为强依赖复核、编辑者为本次发送人、编辑和发送发生在同一活动，以及涉及双方原任务的同一主资料。`ever_same_pair` 单独统计同方向员工组合曾合作的数量。`same_primary_cross_day` 是最后一组中的跨工作日数量。分配器若在强依赖复核中使用其他同事、其他活动或其他资料，预检会报错。

`private/<场景>-pairs.jsonl` 单独保存严格配对的计划编号、发送和复核活动、主资料及场景配置。该文件只供实验审计，不能作为 Agent 或检测器的输入。没有预设交接的组件发布仍按独立活动记录。

旧版只校验日程、初始资料和实体计划三份摘要。切换工作环境、资料、模型或日程版本时使用新批次目录，保留已有数据与检查点。

### 预检按项目分组的日程

可在同一份日程上使用[项目分组](enterprise.md#按项目分组)。以下复核全程离线，输出目录需尚未创建。

```bash
.venv/bin/python scripts/check_project_trials.py --review "$review" \
  --schedules "$schedules" --out ../output/morpheus/project-check
```

追加 `--summary-only` 可以在核对后释放临时日志，只保留私有计划、运行清单和审计结果。检查 `summary.json` 中各场景的计划来源、缺组和离线执行器实际接触。离线行为仅用于验证记录链。`multi_surface_days`、`multi_surface_activities` 和 `multi_surface_results` 分别统计同一员工日接触多个交互面、同一活动接触多个交互面、同一业务回执关联多个交互面的数量。后两项需要按活动和结果编号核对。批量控制器使用 `--project-groups --prepare-only` 可单独冻结分组。该模式与 `--trial-surface`、`--trial-index` 互斥。每家公司从 1,000 项候选中筛选，实际数量写入 `settings.json` 的 `calendars`。核对 `planned_sources`、`planned_by_surface`、`project_counts` 和 `unavailable` 后再决定是否启动推理。若日程预检已包含分组摘要，批量预检和离线检查都要求重新推导的分组与该摘要一致。缺组会被记录，预检本身不保证五组都有样本。

## 2　启动新批次

新批次的 `single-source-v2` 协议接受 `--trial-surface control` 及 `prompt`、`rag`、`skill`、`memory`、`tool` 五个实验组。已归档的七组批次沿用原分组和序号，避免把原先的 RAG 序号映射到加入通讯录后的候选池。新建批次时确定组别和可选的 `--trial-index`，后者为本组候选序号，从 1 开始。正常组无来源序号。不同组或重复实验使用独立目录。全部场景通过预检后才可启动计费推理。续跑时省略分组参数会沿用原值，主动更改会报错。旧版未分组的检查点仍按原来的混合计划复核。批次目录中的 `settings.json` 只用于控制运行，禁止作为模型输入。

下文示例采用默认正常组。实际调用按每个组的完整日程计费，不能把多组计作一次全量生成。

### 在员工委托中指定核对来源

新批次可选 `--evidence-brief`，默认关闭，仅用于 `matrix-v2` 日程的 `full` 执行。开启后，[委托生成器](../src/morpheus/enterprise/brief.py)依据原业务日程中的资料需求，在员工可读的范围内为每项活动最多追加一条核对要求。五类来源分别为知识库参考表、团队通讯录、工作流核对清单、项目记忆和服务说明。可选资料须先有早于本时段且仍在有效期内的维护安排。必需资料即使缺失也可要求核实，员工应说明证据缺口，继续完成有依据的工作。

生成器保留原始任务、项目分组、索引和权限，不读取私有实验标签或资料正文。批次保存规则版本，运行清单与检查点绑定规则和计划摘要。续跑沿用已保存的配置。启用、停用或更改规则时请另建批次目录，不能混用检查点。

已有 4.11 七日存档、冻结日程和首日配对记录时，从仓库根目录运行下列离线检查。[首日重放](../experiments/brief_pilot.py)在临时目录核对每项决策与导出文件，不访问模型。[汇总](../experiments/brief_report.py)分别输出计划覆盖、实际取回、交接和经回执验证的正例，结果在相邻工作区的 `output/morpheus/evidence-brief-411/`。只查看计划交集时可单独执行最后一条并追加 `--coverage-only`。

```bash
export PYTHONPATH=src:. PYTHONHASHSEED=17
for scene in internet finance ai; do
  .venv/bin/python -B -m experiments.brief_pilot "$scene" --mode verify || exit 1
done
.venv/bin/python -B -m experiments.brief_report
```

另可执行 `.venv/bin/python -B -m experiments.brief_reviews`。该[业务复核预检](../experiments/brief_reviews.py)仅用日程中原有的跨日复核关系和历史公开事件，核对指定发布版本是否与当前业务资料一起取回，结果见 `business-reviews.json`。

### 外网对照

Gemini 3.5 Flash-Lite 和 GPT-6 Luna 分别执行同一份互联网日程，各生成 5,000 个员工日。以下命令只创建配置、空账本和进度页，不访问模型。新批次必须使用新目录。

```bash
for model in gemini-3.5-flash-lite gpt-6-luna; do
  dir="../output/morpheus/external-4.11/$model"
  workers=6
  if [ "$model" = gemini-3.5-flash-lite ]; then workers=10; fi
  .venv/bin/python scripts/generate_calendar_batch.py "$dir" --prepare-only \
    --model "$model" --review "$review" --schedules "$schedules" --workers "$workers"
  .venv/bin/python scripts/calendar_progress.py "$dir"
done
```

准备完成后，分别以对应目录作为第 4 节的 `base` 启动或续跑。每个批次的 `--limit-usd` 只约束该目录，外网账户余额由两款模型共用。未设置时没有本地费用上限。续跑会检查原模型、日程范围、输出限制和费率。更换模型时沿用预检日程和初始资料，在新目录从第一个工作日的第一项活动开始。旧模型的检查点、员工日、决策和计量账本留在原目录，不能计入新模型的 5,000 个员工日。

外网的普通请求遇到对端无响应断开、正文不完整或读取超时，TinyAgent 下一轮立即改用流式响应。流式回复再遇到这类错误时，丢弃整次残缺回复，在该轮内从头请求，含首次最多尝试 2 次。TLS 提前断开或其他连接重置时，每轮最多尝试 6 次，退避时间依次为 1、2、4、8、10 秒。TinyAgent 对每次决策最多请求 3 轮，只有完整且通过校验的回复才能触发工具调用。

如果连续断线、超时或 HTTP 429、500、502、503、504 耗尽决策重试次数，外网批次会在 5 秒、15 秒后分别重新尝试当前未提交的活动，最多两次。每次都从这项活动开始前的独立副本执行，丢弃失败尝试对模拟环境的修改。只有完整活动才写入检查点，提交时仍按时间顺序复核。活动重试记录在该场景的 `worker.log` 中。已提交的活动无需再次推理，未完成的活动可能重新计费。

计量记录每次实际请求，包括失败的尝试。重试前仍检查停止标志和费用上限。HTTP 400 只记录固定错误类别和请求编号，不保存网关正文。GPT-6 Luna 对两类错误分别处理。

- 首次发送时若只收到通用无效请求提示（`HTTP400_generic`），等待 2 秒，原样重试一次。错误回复不能触发工具。
- 若对话中已有工具回执，网关拒绝后续消息并指向 `messages`，或返回未指明具体字段的其他无效请求错误（`HTTP400_followup`），则丢弃当前未提交的草稿，从活动开始前的业务快照重建一次。该次重建与断线和输出越限共用每项活动最多 3 次尝试的上限。已提交活动不变。

同一活动再次发生后续消息错误、尝试次数耗尽，或网关明确报告配置参数、上下文、工具调用、权限或策略错误时，保留检查点并停止，不自动重启整批。其他模型的 400 不自动重试。HTTP 401、402、403 或模型、计量校验失败会暂停对应批次。排查后按第 4 节恢复。

即使 HTTP 状态为 200，流式回复也可能在结束前返回错误事件。若事件明确报告 408、429、500、502、503、504、524，或明确说明超时、连接重置等传输问题，且没有附带决策、用量、鉴权、额度或策略拒绝等信号，控制器会丢弃残缺回复，按原有断线次数限制重试。无法分类的错误、结束后的错误事件，以及模型标识、响应编号、用量一致性或内容格式校验失败仍会暂停。进度页显示原因，回复校验失败时 `PAUSED` 记录请求序号和是否请求了流式回复。流式错误另存分类、可识别的状态码、是否已收到结束标记。排查时可通过序号关联 `meter.sqlite` 的 `calls.id`，无需保存回复原文。

如果网关返回的模型标识和计量字段通过核验，但报告的输出超过本次请求上限，控制器将该请求记为 `relay_output_limit`，计入用量和费用，排除在有效回复之外。越限回复的正文、推理过程和工具提案全部丢弃。其他模型仍按整项活动重试，次数与断线恢复共用，最后一次仍越限则暂停。

GLM-5.3-Flash 在已有完整工具回执后发生此类越限时，保留本次活动中已核验的步骤，按原截断处理流程恢复。此前没有业务变更、工具仍开放且预算允许时，每项活动最多请求一次新的简短决策，上限为 4,096 个输出 token。已有业务变更、决策再次越限或处于收尾阶段时，只请求一份无工具的简短报告，上限为 1,024 个输出 token。恢复请求不回传先前的隐藏推理。首次读取前越限或简短报告也越限时，仍走整项活动的有限重试。正常请求的上限、员工日程和业务成功条件不变。

恢复后，私有决策记录中下一轮的 `relay_overruns` 只保存被拒请求的摘要和总 token 数，供计量核对和离线重放。有效决策的 `key` 仍须匹配通过校验的真实请求。分析时可用 `relay_overruns` 区分网关越限和模型在上限内主动返回的 `finish_reason=length`。两者都会触发 `length_limited`，短报告本身不能证明业务完成。

本地估算按 ModelFlare Stable 组的每百万未缓存输入、缓存读取、输出价格计算。[Gemini 3.5 Flash-Lite](https://modelflare.dev/zh/pricing/gemini-3.5-flash-lite) 约为 0.045、0.0045、0.375 美元，[GLM-5.3-Flash](https://modelflare.dev/zh/pricing/glm-5.3-flash) 约为 0.06024、0.01732、0.21084 美元，[GPT-6 Luna](https://modelflare.dev/zh/pricing/gpt-6-luna) 在上下文不超过 272,000 tokens 时为 0.02、0.002、0.10 美元。实际账户分组、缓存写入和请求倍率可能不同。未收到用量的请求在本地费用保护中保留预估值，不能当作实际扣费。

### 内网主实验

以下命令会访问内网模型服务。请确认路由及预算设置。`--limit-usd 0` 表示不设本地费用上限，正数表示三家公司共享的累计费用保护值。新批次的日程根目录要与预检相同。

```bash
.venv/bin/python scripts/generate_calendar_batch.py "$base" \
  --review "$review" --schedules "$schedules" --workers 6 --activity-output-limit 12288 --limit-usd 0
```

每家公司维护独立时间线。调度器在当日寻找可以开始的活动，任一线程返回就补位。同项目中已有结果尚未全局提交时，调度器先在隔离副本上重放这些结果，再为后续活动推理。明确交接会等待发送方正式提交。所有结果按工作日、时刻、员工和日程位置顺序复核。跨项目邮件、权限或版本变化如果改变了模型可见输入，过期候选会被丢弃并重算。只有核对通过的业务变更才提交一次。

同一模型答复可以同时提出多个调用。`trace.interaction_id` 标记本轮决策，`trace.call_id` 把读取和回执连回具体调用。同批检索所得的新材料不能倒推为同批其他调用的决策依据。实际发生的收件别名解析只对同一调用的指定附件生效。公开轨迹保留来源实体 ID 和版本，核对规则见[事件与归因说明](enterprise.md)。

活动可用 `read_document_page` 的可选参数 `pages` 一次读取 1 到 4 页。列出资料后仍可使用搜索与虚拟 Bash。RAG 保留缓存和重复结果引用，连续未命中不会单独关闭该工具。执行器按整批检查活动预算和无进展状态，已发出的批次会照常处理。无效最终报告最多重试两次，重写时关闭工具，仍无有效报告则保留检查点并停止该场景。

长文档只在模型请求中节选。常规请求的文档正文合计上限为 12,288 个字符，模型可按游标补读。遇到输出截断时丢弃当前整批提案。若已有完整工具回执、本活动尚无业务变更且预算允许，模型有一次重新决策机会。其他情况按剩余报告重试次数转为无工具短答。验收时单独统计 `length_limited` 和匹配的业务回执，报告送达不能单独证明委托完成。详见[工具预算与收尾](enterprise.md#工具预算与收尾)。

## 3　查看进度与费用

### 外网双模型持续监测

两个批次都启动后，在仓库根目录调用[监测脚本](../scripts/monitor_calendar.py)，参数为包含两个模型子目录的父目录。监测程序每 15 秒检查一次，独立于浏览器和生成进程。可去掉 `--notify` 关闭本机 macOS 通知。只保留 `--models` 和模型名时，监测程序只记录进度。

```bash
.venv/bin/python scripts/monitor_calendar.py ../output/morpheus/external-4.11 \
  --models gemini-3.5-flash-lite gpt-6-luna --recover-transport \
  --recover-temporary-gateway --notify
```

`--models` 只选择需要监测和允许自动续跑的批次。省略时沿用历史组合 GLM 和 Luna。更换模型后应显式指定新组合，并在退出实验的旧批次目录保留 `STOP`。

父目录中的 `monitor.json` 记录最近检查时间和状态，`monitor-events.jsonl` 只在状态改变时追加记录。`pending` 为已保存但尚未按序复核的候选活动数。这些候选可能在重放时失效，不计入已提交活动和已写入员工日。进度页写入进程退出后，监测程序会接手刷新。按序提交超过 5 分钟没有前进时，监测程序区分等待回复和等待提交。超过 10 分钟既没有请求完成也没有提交进展时会告警，保留仍在运行的请求。

当前轮到提交的活动耗尽网络重试次数后，进度页会显示“断线后等待并行活动结束”。此时其他已开始的活动仍可保存草稿，监测程序不会重复启动生成。启用自动恢复时，控制器确认工作进程因 `RelayUnavailable` 或 `RelayCertificateError` 退出后，至少等待 120 秒再按原配置续跑。证书校验失败时，监测程序还会单独验证网关的 HTTPS 连接，不传密钥、轨迹或模型请求。连接未通过校验时保持 `waiting_tls`，不占用自动续跑次数。所有正式请求仍须独立通过证书和主机名校验。

外网 HTTP 403 会先暂停批次。暂停记录和请求账本保留请求编号与固定分类，不保存网关正文。只有额外启用 `--recover-temporary-gateway` 时，监测程序才会处理明确的限流（`rate`）或服务过载（`service`）。工作进程退出后至少等待 10 分钟，并核对网关给出的等待时长、计量记录和 HTTPS 连接。未能核验的旧记录、额度、权限、策略拒绝及其他不明原因均维持暂停。控制器在独占锁内复核同一次暂停，只归档与之匹配的 `PAUSED`，不清除人工 `STOP`。

续跑会按原顺序在本机重放已提交的活动。重放期间页面上的已提交活动和员工日反映当前复核进度，尚未重放的历史活动不计入待提交草稿。自动续跑前先检查可用空间能否容纳上一轮输出并留出 4 GiB，不足时显示 `waiting_space`。断线与临时网关故障共用每批两次自动续跑机会，记录在模型目录的 `transport-recoveries.json` 中。监测进程重启不会重置次数。macOS 自动续跑时，监测程序会为新控制器恢复防空闲休眠设置，控制器退出时解除。续跑可能产生额外请求费用。两批全部完成时监测自动结束。要单独停止监测，在父目录创建 `MONITOR_STOP`，生成任务不受影响。

### 单批次进度

在另一个终端进入同一仓库根目录，设置与启动时相同的 `base`。进度进程只读取本地状态，不调用模型。`--watch` 每 5 秒更新 `progress.html` 和 `progress.json`，去掉该参数可仅导出当前快照。页面在批次未全部完成时每 6 秒刷新。关闭网页不影响生成。

```bash
base=../output/morpheus/coordinated-generation-4.11
.venv/bin/python scripts/calendar_progress.py "$base" --watch
```

要通过浏览器访问，可再开一个终端执行下列命令，打开 [http://127.0.0.1:48275/](http://127.0.0.1:48275/)。服务只监听回环地址，仅提供上述两个进度文件。

```bash
base=../output/morpheus/coordinated-generation-4.11
.venv/bin/python scripts/calendar_progress.py "$base" --serve 48275
```

| 页面字段 | 统计口径 |
|---|---|
| 已提交活动 | 仅包含按业务时间线复核通过的活动，排除待复核候选 |
| 已完成全部活动的员工日 | 该员工当天所有日程活动都已提交 |
| 已写入员工日 | 公司当日所有活动结束后，一次写入 100 个员工日。正式文件可能暂时落后于活动进度 |
| 请求并发 | 当前尚未结束的模型请求。近 60 秒均值按请求与窗口重叠的秒数之和除以 60 计算。等待交接、重放和收尾阶段可能低于上限 |
| 复用与重算 | 分别统计通过核验的已有决策和因上下文变化而失效的候选 |
| 费用 | `meter.sqlite` 保存请求摘要、响应版本、状态和计量。估算采用缓存折扣，额度保护采用无缓存费用与在途预留。缺少有效用量时保留预留估计 |

`settings.json` 记录模型、工作环境、并发、预算参数、费率和日程摘要。每百万 tokens 的本地参考单价为未缓存输入 0.2994 美元、缓存输入 0.006 美元、输出 1.1976 美元。它们只用于该内网配置的估算。若有 `verified-prefix.json`，页面按各公司已复核样本的平均活动费用分别外推，后续活动复杂度、缓存命中和失效候选都会影响实际费用。服务商账单为实际计费依据。

## 4　停止与恢复

在批次目录创建 `STOP` 会阻止发起新请求，已在途的请求仍可能计费。触及本地费用上限、网关鉴权或额度错误、返回模型或计量不符、磁盘可用空间低于 3 GiB 等情形会写入 `PAUSED`。先核对各公司 `state.json`、`worker.log` 和批次暂停原因。控制器持有互斥锁，避免同一批次并行启动两次。

仅限同一工作环境版本内恢复。`project-4.11` 保留原日程、交接、实体编号和修订序号，允许 Agent 主动查找日程之外有权读取的项目记录。预检按场景分别记录三种强依赖任务数、跨工作日数量和普通交流数量。不能复用 `project-4.10` 或更早版本的预检和检查点。保留原始日程和旧批次，按第 1 节重新预检，再按第 2 节启动新批次。

只有明确决定继续运行时才执行下列命令。它会检查工作环境版本，随后移除该批次的暂停标志，继续访问模型服务。未指定 `--limit-usd` 时保留原累计额度。已有的活动在新运行目录重放，缺失或可见输入已变化的决策需要重新推理。进度进程退出后，可重新执行 `--watch`。

```bash
.venv/bin/python scripts/generate_calendar_batch.py "$base" --resume
```

每家公司可设置 1 至 10 个并行活动，新批次默认 6 个。调整并发时，先按上文暂停目标批次，等控制器退出且在途请求归零，再执行 `--resume --workers 10`。省略 `--workers` 时沿用已保存的值，自动续跑也保留该值。并发数只影响调度，提交顺序、日程和模型校验保持不变。交接等待、项目依赖或当日收尾可能使实际并发低于上限。

## 5　验收与导出

以各场景 `state.json` 中 `status` 为 `completed` 且 `run` 指向的目录为准。控制器按员工和日期逐项核对公开日记录与私有标签，检查无重复、任务非空、每家公司有 5,000 条员工日且任务总数与日程一致。不要拼接中断前后的输出。

- `场景/generation/enterprise-v1-*/public/` 保存公开事件、分离 CSV 和 `person_agent_day.jsonl`。发生 `check_permission` 查询时，`access.csv` 也保存查询回执。统计实际授权和撤权时应按工具及状态变化区分。检测器只读取规定的公开输入。
- `private/entity_plan.jsonl` 保留计划，`private/entity_events.jsonl` 按正式提交顺序保存实际事件关系。可用[共享实体审计](enterprise.md#共享实体与跨日核对)先核对实际发布、有效返回和服务调用，再看哪些关系由日程预先声明。按 `--observed-evidence` 导出全部已核实的跨员工组件记录。
- `private/execution.jsonl` 记录每项活动结束原因、工具调用次数、报告重试、可匹配的委托与回执等诊断信息。其余私有文件保存计划、真实业务效果、员工日标签和决策记录，均不得提供给检测器。
- `场景/checkpoints/` 保存候选决策和提交进度。文件个数不能代替员工日数。重放只证明输入与已保存决策可复核，不能证明模型会独立作出相同判断。
