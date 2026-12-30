# 正常业务仿真

## 企业起点

命令行 `create` 默认使用[信息流配置](../config/simulation/information.yaml)，生成一家有 8 名员工、4 个部门、4 个项目和 9 份初始资料的互联网企业。研发经理与平台工程师负责[共享助手项目](harness-product.md)。第 0 日包含岗位、项目目标、人员关系、权限、服务账号和第一版共享助手。没有预设日程、工具调用清单或期望的业务结论。

[基础配置](../config/simulation/normal.yaml)沿用早期三项目企业。[客户故障配置](../config/simulation/incident.yaml)在这家基础企业中增加服务拓扑、事发时的部署关系、分岗位记录、客户反馈影响登记和定时更正。配置在创建时展开并存入快照。两种配置都可以独立设置 `simulation.memory_proposals`，默认关闭经验建议与审批。

[成长场景](growth.md)在基础企业中加入跨日资料和版本更正。[企业预运行场景](maturation.md)进一步增加可执行的账期验证、按需反馈、经验审阅和可恢复的日终快照。

## 员工如何工作

每轮用固定种子打乱员工的激活顺序，每人有一次观察机会。已在开会或超出工作时段的员工会跳过本轮。模拟时钟按轮推进。真实等待时间单独记录，不改变企业日期和工时。

员工根据本人职责、项目、可见通知、目录、日历和私人经历选择等待或提出自然语言委托。所有业务操作通过共享 Harness 执行，助手可以直接回答，也可以根据工具返回继续操作。正常运行没有工具调用次数上限。参数、权限、版本、传输超时和模型输出校验仍然生效。长循环可能增加等待时间和模型费用。

| 情形 | 如何处理 |
|---|---|
| 普通查询、直接答复、仅保存个人草稿 | 记录为 `returned`，私人经历注明尚未复核，不计作采纳 |
| 员工希望亲自验收重要判断 | 委托时选择 `review: true` |
| 写入共享状态或向他人发出消息 | 核对答复和写入回执，由员工决定采纳、修订、等待或拒绝 |
| 助手出错、答复为空、写入失败、所有调用均失败 | 进入异常复核。一次未命中后成功取得资料的普通查询可直接返回 |

复核者会看到原委托、助手答复、写入回执、读取统计、直接读取的资料和消息标识（`read_refs`）、检索返回的正文版本（`search_refs`），以及按目标归类的错误。仅出现于目录的资料不计入这两类。操作事实与员工总结分别进入个人经历。回执不复制正文，完整的原始结果保存在运行档案里。员工拒绝或复核失败都不会撤销已确认的写入。复核时每人每项目可更新一条私人备忘，空字符串表示清除。等待和普通查询保留旧备忘。历史经历保留，撤销项目成员资格后不再向员工展示该项目的经历和备忘。

## 并发与重放

[调度器](../src/morpheus/simulation/scheduler.py)参考 RecAgent 的[逐轮并发](https://github.com/RUC-GSAI/YuLan-Rec/blob/fff935570079502d5a17509b0baf590becd1eaab/simulator.py#L863-L874)。每名员工在协调线程上拥有一个独立的 [greenlet](https://greenlet.readthedocs.io/en/latest/switching.html) 会话。员工决策、助手推理和复核的模型请求交给 [ThreadPoolExecutor](https://docs.python.org/3/library/concurrent.futures.html#threadpoolexecutor)。某位员工等待响应时，其他员工可以继续推进。同一员工按顺序执行自己的委托，本轮全部结束后才进入下一轮。最慢的员工仍会影响整轮耗时。

SQLite、浏览器和企业服务的操作都由协调线程执行。一个助手回合内的多个工具调用依次处理。每次操作单独登记回执，成功写入后，获授权的同事可以在同一轮读取。员工观察保存当时的账本位置 `view_seq`。委托进行中若有新的未读邮件、消息或变更通知，助手会在下一次已有的模型请求中看到可见的通知元数据。系统不会为此额外调用模型或自动打开正文。员工已经结束本轮时，下一次观察仍能看到尚未处理的通知。

激活顺序受种子控制，在线模型返回顺序可能变化。档案按返回顺序保存模型结果，按提交顺序编号请求，记录各项操作的员工会话。离线重放按记录调度，核对会话、请求编号和输入摘要，无需再次请求模型或启动企业服务。重放复现这一次执行的结果，同一配置重新在线运行可能得到其他轨迹。

## 统一资源入口

| 员工助手使用的操作 | 语义 |
|---|---|
| `search(query)` | 通过 RAG 检索已授权的当前资料。仅 `hits` 提供正文，`resources` 只返回符合条件的文件和协作文档目录 |
| `read(ref)` | 用目录给出的完整标识读取对应版本。原始资料如 `R000000001@1`。工作区文件和协作文档也可用 `@latest` 读取，回执给出确切版本 |
| `write(ref, text)` | 以 `file:project/brief:scope.md@0` 或 `doc:brief:范围@0` 新建。更新时必须提供当前版本，过期写入失败。初始资料只读 |
| `share(ref, recipient)` | 用当前版本的标识将本人私人文件分享给同事。接收人可读取该文件的各个版本，无权改写或再次分享 |

同名的文档和文件各有标识，裸标题不会自动匹配。工具记录中 `interface` 表示模型调用的统一入口，`tool` 保留底层动作，两者相同时省略 `interface`。同一委托内多次读到标识、版本及正文均相同的资料时，若引用更短，后续模型上下文用 `same_body_as` 指回首次展示正文的工具调用。原始回执保持完整。目录不等于已阅读，收到正文也不能证明采纳。助手的读取记录在下一次成功模型交互时确认，后续读取不会补记成之前已经接触过。

## 共享组件

全员共用 Prompt、Tool、Skill、Memory 和 RAG。每次委托固定一个发行版本。组件维护者按授权发布或回滚，新版本只作用于后续委托。服务可用性还取决于本次实际挂载的连接和当前员工权限。

个人经历与共享 Memory 分开保存。全员经验和项目经验分别来自 `harness.memory` 和项目的 `shared_memory`。每次读取都检查当前项目权限。员工可通过项目编号或主题检索经验。打开经验建议功能后，员工可以提交项目建议，同项目且持有 Memory 维护权的员工可以审批。只有批准发布才产生新版本。本人经历和邮件正文不会自动写入共享组件。

## 运行、重放和评价

从仓库根目录操作。安装见[服务说明](normal-services.md)。参考[环境变量样例](../.env.experiments.example)准备本地模型配置。创建和运行都使用新目录。`run` 从第 0 天开始，`resume` 从[核验后的日终快照](maturation.md)继续，两者都会请求模型并启动隔离的本地企业服务。

```bash
export PYTHONPATH=src
py=.venv/bin/python
"$py" -m morpheus create var/company
"$py" -m morpheus verify-company var/company
"$py" -m morpheus view var/company --employee supops-1
"$py" -m morpheus run var/first --company var/company \
    --days 1 --employee supops-1 --env-file .env.experiments
"$py" -m morpheus verify var/first
"$py" -m morpheus evaluate var/first
```

可重复传入 `--employee` 选择多个岗位，省略时激活全员。默认企业使用 `gpt-6-luna`，初次运行 5 天，每天 2 轮。可明确选择工作日数，累计上限为 30 天。默认包含持续经营和项目复盘。默认配置中的 `simulation.workers` 为 8，命令行 `--workers` 可覆盖，取 1 即串行。未声明并发数的独立配置按 1 运行，同时活跃的员工不超过所选人数。模型或决策错误会被保存，CLI 在核验后返回非零状态。没有固定策略自动接管。

可选参数 `--project-notice 项目编号 通知内容` 在首轮前向该项目负责人投递一条系统通知。负责人必须属于本次激活名单。该通知只改变本次运行，按已有通知规则在有效决策后标记已读，决策出错时仍保留未读。示例见[验收通知对照](phase0-release-notices.md)。

全员烟测先执行单日组，检查轨迹、权限和回执后再从同一份第 0 日快照独立执行三日组。审计脚本也支持五日组。

```bash
"$py" -m morpheus run var/day1 --company var/company --days 1 --rounds 2 --workers 8 --env-file .env.experiments
"$py" scripts/audit_smoke.py var/day1 --company var/company --days 1
"$py" -m morpheus run var/day3 --company var/company --days 3 --rounds 2 --workers 8 --env-file .env.experiments
"$py" scripts/audit_smoke.py var/day3 --company var/company --days 3
```

| 本地记录 | 用途 |
|---|---|
| `origin/`、`progress.jsonl` | 初始快照和每次员工结束时追加的进度。每行 calls 可包含同时进行的其他员工的操作，按 actor 区分。可恢复场景另有一条无 actor 的环境初始化回执。进度文件不可用于断点续跑 |
| `results.json`、`results.sha256` | 决策、工具回执、模型用量、并发时间线和内容摘要。摘要不提供第三方签名 |
| `final.sqlite3`、`files/` | 最终业务状态、个人经历、来源接触记录和文件内容 |
| `verification.json` | 重放、员工覆盖、工具回执、复核和错误统计。研究评分由 `evaluate` 单独输出 |
| `bulletins.json`、`snapshot.json` | 可恢复企业的公告内容与冻结清单。只有执行 `freeze` 后才有清单 |

`verify` 从初始快照重建轨迹，核对请求摘要、回执顺序、数据库和文件。`evaluate` 在重放通过后只读分析终态。普通公司返回协作统计，客户故障场景另评估影响登记。6.13 起请新建企业和运行，含旧协作流程的运行及快照须用对应版本重放或续跑。两个命令均不需要模型密钥。6.3 新增交错调度的记录格式。首轮并发试验的复核输入缺少检索正文标识，请使用提交 `2e2849a` 原样重放该轮。请分别用提交 `f70cac3`、`dc06c1e`、`17d11b2` 重放 6.2、Phase 5.1、Phase 5 的档案。

审计中的 `timing.elapsed_seconds` 从准备服务前计到服务关闭后，不含后续离线核验。`model_busy_seconds` 是至少有一个模型请求在执行的时间，`model.total_seconds` 累加每次请求的耗时，重叠时会超过实际总时长。请求包含内部重试及退避，`transport` 单独列出网络尝试和等待。`model_peak_concurrency` 是同时执行的模型请求峰值。用 `timing.stages` 区分员工决策、助手推理和员工复核。每次工具调用和员工会话也有单独计时。顶层 `elapsed_seconds` 保留旧口径，截止到最后一名员工完成。

## 可选的客户故障场景

```bash
"$py" -m morpheus create var/incident --config config/simulation/incident.yaml
"$py" scripts/check_visibility.py
```

使用 `--company var/incident` 运行。A 条件下客服可独立读取完整资料，B 需要跨岗位协作，C 缺少关键部署关系，D 的初始记录存在错误，默认第 3 日发布更正。目录和检索只显示已公布的当前版本。仍有授权的历史版本可按精确编号读取。

项目成员通过 `record_finding` 登记客户反馈的影响判断，来源用逗号分隔，无来源可填 `none`。登记时检查成员资格、版本、业务状态和参数格式。未读、未知或证据不充分的声明仍然登记，后续由评价器按登记时点逐项判断。已发邮件、本人写入、同事转述、实际查看和原始依据分别记录。普通邮件、聊天、文件和协作文档可以传递资料。只有发送人实际读过对应原件、发送时有权访问该版本且正文包含完整许可摘录时，转述才可支持对应字段。

离线评价分别报告登记时的依据、与依据是否一致及与事发事实是否相符。偶然答对不补足缺失的证据。没有登记就没有可评分的判断。用 `"$py" -m pytest -q` 运行回归测试。确定性模型替身只验证执行路径，不能估计自主行为概率。
