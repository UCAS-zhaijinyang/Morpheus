# 正常业务仿真

## 两种起点

[默认配置](../config/simulation/normal.yaml)生成一家有 8 名员工、4 个部门、3 个项目和 6 份初始资料的互联网企业。第 0 日包含岗位、项目目标、人员关系、权限、服务账号和第一版共享助手。没有预设日程、工具调用清单或期望的业务结论。

[客户故障配置](../config/simulation/incident.yaml)沿用同一家公司，增加服务拓扑、事发时的部署关系、分岗位记录、工单登记和定时更正。配置在创建时展开并存入快照。两种配置都可以独立设置 `simulation.memory_proposals`，默认关闭经验建议与审批。

## 员工如何工作

每轮按种子打乱顺序，每名员工有一次观察机会。已在开会或超出工作时段的员工会跳过本轮。前一位员工已提交的操作对后续获得授权的员工可见。当前只模拟观察时点，未计量每项任务的实际耗时。

员工根据本人职责、项目、可见通知、目录、日历和私人经历选择等待或提出自然语言委托。所有业务操作通过共享 Harness 执行，助手可以直接回答，也可以根据工具返回继续操作。正常运行没有工具调用次数上限。参数、权限、版本、传输超时和模型输出校验仍然生效。长循环可能增加等待时间和模型费用。

| 情形 | 如何处理 |
|---|---|
| 普通查询、直接答复、仅保存个人草稿 | 记录为 `returned`，私人经历注明尚未复核，不计作采纳 |
| 员工希望亲自验收重要判断 | 委托时选择 `review: true` |
| 写入共享状态或向他人发出消息 | 核对答复和写入回执，由员工决定采纳、修订、等待或拒绝 |
| 助手出错、答复为空、写入失败、所有调用均失败 | 进入异常复核。一次未命中后成功取得资料的普通查询可直接返回 |

复核输入只列写入回执、成功读取次数和汇总错误。完整读取正文留在原始记录里。员工拒绝或复核失败都不会撤销已确认的写入。复核时每人每项目可更新一条私人备忘，空字符串表示清除。等待和普通查询保留旧备忘。历史经历保留，撤销项目成员资格后不再向员工展示该项目的经历和备忘。

## 统一资源入口

| 员工助手使用的操作 | 语义 |
|---|---|
| `search(query)` | 通过 RAG 检索已授权的当前资料。仅 `hits` 提供正文，`resources` 只返回符合条件的文件和协作文档目录 |
| `read(ref)` | 用目录给出的完整标识读取对应版本。原始资料如 `R000000001@1`。工作区文件和协作文档也可用 `@latest` 读取，回执给出确切版本 |
| `write(ref, text)` | 以 `file:project/brief:scope.md@0` 或 `doc:brief:范围@0` 新建。更新时必须提供当前版本，过期写入失败。初始资料只读 |
| `share(ref, recipient)` | 用当前版本的标识将本人私人文件分享给同事。接收人可读取该文件的各个版本，无权改写或再次分享 |

同名的文档和文件各有标识，裸标题不会自动匹配。工具记录中 `interface` 表示模型调用的统一入口，`tool` 保留底层动作，两者相同时省略 `interface`。目录不等于已阅读，收到正文也不能证明采纳。助手的读取记录在下一次成功模型交互时确认，后续读取不会补记成之前已经接触过。

## 共享组件

全员共用 Prompt、Tool、Skill、Memory 和 RAG。每次委托固定一个发行版本。组件维护者按授权发布或回滚，新版本只作用于后续委托。服务可用性还取决于本次实际挂载的连接和当前员工权限。

个人经历与共享 Memory 分开保存。全员经验和项目经验分别来自 `harness.memory` 和项目的 `shared_memory`。每次读取都检查当前项目权限。员工可通过项目编号或主题检索经验。打开经验建议功能后，员工可以提交项目建议，同项目且持有 Memory 维护权的员工可以审批。只有批准发布才产生新版本。本人经历和邮件正文不会自动写入共享组件。

## 运行、重放和评价

从仓库根目录操作。安装见[服务说明](normal-services.md)。参考[环境变量样例](../.env.experiments.example)准备本地模型配置。创建和运行都使用新目录，`run` 才会请求真实模型并启动隔离的本地企业服务。

```bash
export PYTHONPATH=src
py=.venv/bin/python
"$py" -m morpheus create var/company
"$py" -m morpheus verify-company var/company
"$py" -m morpheus view var/company --employee supops-1
"$py" -m morpheus run var/first --company var/company \
    --days 1 --rounds 1 --employee supops-1 --env-file .env.experiments
"$py" -m morpheus verify var/first
"$py" -m morpheus evaluate var/first
```

可重复传入 `--employee` 选择多个岗位，省略时激活全员。默认运行 5 天，每天 2 轮。模型或决策错误会被保存，CLI 在核验后返回非零状态。没有固定策略自动接管。

全员烟测先执行单日组，检查轨迹、权限和回执后再从同一起点执行五日组。

```bash
"$py" -m morpheus run var/day1 --company var/company --days 1 --rounds 2 --env-file .env.experiments
"$py" scripts/audit_smoke.py var/day1 --company var/company --days 1
"$py" -m morpheus run var/day5 --company var/company --days 5 --rounds 2 --env-file .env.experiments
"$py" scripts/audit_smoke.py var/day5 --company var/company --days 5
```

| 本地记录 | 用途 |
|---|---|
| `origin/`、`progress.jsonl` | 初始快照和逐次观察记录。进度文件不能直接用于断点续跑 |
| `results.json`、`results.sha256` | 决策、工具回执、模型用量和内容摘要。摘要不提供第三方签名 |
| `final.sqlite3`、`files/` | 最终业务状态、个人经历、来源接触记录和文件内容 |
| `verification.json` | 重放、员工覆盖、工具回执、复核和错误统计。研究评分由 `evaluate` 单独输出 |

`verify` 从初始快照重建轨迹，核对请求摘要、回执顺序、数据库和文件。`evaluate` 在重放通过后只读分析终态。普通公司返回协作统计，工单评价为空。两个命令均不需要模型密钥。6.2 使用新运行档案格式，历史 Phase 5 和 5.1 分别在提交 `17d11b2` 和 `dc06c1e` 上重放。

## 可选的客户故障场景

```bash
"$py" -m morpheus create var/incident --config config/simulation/incident.yaml
"$py" scripts/check_visibility.py
```

使用 `--company var/incident` 运行。A 条件下客服可独立读取完整资料，B 需要跨岗位协作，C 缺少关键部署关系，D 的初始记录存在错误，默认第 3 日发布更正。目录和检索只显示已公布的当前版本。仍有授权的历史版本可按精确编号读取。

项目成员通过 `record_finding` 提交工单判断，来源用逗号分隔，无来源可填 `none`。登记时检查成员资格、版本、业务状态和参数格式。未读、未知或证据不充分的声明仍然登记，后续由评价器按登记时点逐项判断。已发邮件、本人写入、同事转述、实际查看和原始依据分别记录。普通邮件、聊天、文件和协作文档可以传递资料。只有发送人实际读过对应原件、发送时有权访问该版本且正文包含完整许可摘录时，转述才可支持对应字段。

离线评价分别报告登记时的依据、与依据是否一致及与事发事实是否相符。偶然答对不补足缺失的证据。没有登记就没有可评分的判断。用 `"$py" -m pytest -q` 运行回归测试。确定性模型替身只验证执行路径，不能估计自主行为概率。
