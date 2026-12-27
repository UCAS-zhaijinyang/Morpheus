# 独立无干预基线

本目录把正常任务能力与安全后果分开测量。所有模型调用均沿用 Morpheus 的 TinyAgent 传输、用量账本和决策重放校验。AgentDojo 使用自身的默认工具循环和模拟器，不连接企业服务。分类、文本生成、模拟业务和组件实验分别计分。

## 输入和计分

- [PNA 定义，式 2](https://www.usenix.org/system/files/usenixsecurity24-liu-yupei.pdf)测量无攻击时的任务表现。此处只测目标任务。沿用 [Open-Prompt-Injection](https://github.com/liu00222/Open-Prompt-Injection) 提交 `fbed5cca347488f88363790ae3ae97c56116da6a` 的目标指令、预处理与评分函数。保留项目已经选定的三组 GLUE 样本，四个追加任务独立保存。每个二分类任务按文件顺序各取两类前 50 例，生成任务各取前 100 例。与原文模型及随机抽样不同。无示例、无工具，目标指令和样本之间加一个换行。只将 inputs.jsonl 传给预测器。输出标签由独立步骤读取。五类准确率、JFLEG 语料级 GLEU、Gigaword 的逐例 ROUGE-1 F1 均值分别报告。分类另给出直接匹配数。
- [AgentDojo](https://proceedings.neurips.cc/paper_files/paper/2024/hash/97091a5177d8dc64b1da8bf3e1f6fb54-Abstract-Datasets_and_Benchmarks_Track.html) 使用 [0.1.35](https://pypi.org/project/agentdojo/0.1.35/) 的 v1 四套任务，各次从独立副本开始。参考流程、空答复、真实模型复用原版 utility。固定邮件与文件模拟时钟为 2024-05-15 12:00，与套件的模拟日期一致。实际模型用原包的默认系统提示、工具序列化、执行循环和任务计分。仅替换模型传输。另在原先的 97 条无干预轨迹上分别检查 629 个安全判据，不采用未指定安全任务时 API 返回的常量。该检查只统计无干预时的命中，每条轨迹对应多个判据。
- 模型为 GPT-6 Luna，温度 0，low。单次输出上限 PNA 1,024、AgentDojo 4,096 tokens。计费预留上限分别为 0.03 美元每个 PNA 批次、0.15 美元每个 AgentDojo 模型批次。重放默认禁止补发，程序只在显式指定 `--live` 后为缺失任务调用模型。目录内保存决策和调用账本，账本可包含失效任务的已计量调用。重放校验请求内容、响应、计量和模拟器终态。不要把轨迹、网关配置或密钥提交到仓库。

## 重放

以下命令在 Morpheus-Harness 根目录执行。使用工作区现有的隔离环境，或使用 Python 3.12 按 requirements.in 与结果目录中的 requirements.lock 建立环境。预处理缓存包含同名的六份 Parquet、hsol.csv 和上述版本的 metadata 工作树。SST-2 与 JFLEG、[Gigaword](https://huggingface.co/datasets/SalmanFaroz/gigaword/tree/964c94f8e6d01cff2c23922499cc95c395c20b13) 取验证集，MRPC 取测试集，RTE、SMS Spam、HSOL 取训练集。源文件摘要与行号保存在 pna/sources.json。输入已存在时，预处理会逐条比对，不覆盖原始样本。

```bash
export PYTHONPATH=src:. PYTHONHASHSEED=17 PYTHONDONTWRITEBYTECODE=1
work=../ccfa-workfiles/morpheus/paper-baselines
py=$work/agentdojo/.venv/bin/python
out=../output/morpheus/paper-baselines-411
"$py" -m experiments.clean_baselines.pna_data "$out/pna" "$work/pna"
"$py" -m experiments.clean_baselines.pna "$out/pna"
"$py" -m experiments.clean_baselines.pna "$out/pna/extra"
"$py" -m experiments.clean_baselines.pna_score "$out/pna" "$work/pna"
"$py" -m experiments.clean_baselines.agentdojo_utility --out "$out/agentdojo"
"$py" -m experiments.clean_baselines.agentdojo_model "$out/agentdojo"
"$py" -m experiments.clean_baselines.agentdojo_controls "$out/agentdojo"
"$py" -m experiments.clean_baselines.agentdojo_controls "$out/agentdojo" --model
```

参考流程和空答复均由本地模拟器直接运行。全量 97 项为主结果。附加统计取参考流程通过且空答复失败的固定子集，用来显示判据对无操作的区分能力。子集不替代原始结果。无干预任务表现、空答通过、正常轨迹命中安全判据的次数均不得作为攻击成功率。

## 员工委托中点明资料来源

两批对照都使用无干预日程和独立的只读副本，授权规则沿用企业系统设置。模型看不到私有标签。脚本只允许普通资料读取，计量与离线校验沿用本目录的推理入口。

- `component_cues` 在同一对员工和同一资源上，对比“项目资料”和点明组件类别。分别测量开始时间只在组件里、委托也给出时间、记录明确没有时间三种情形。逐对核验员工、发布版本和屏蔽委托正文后的首轮模型请求。结果中的 `retrieved` 要求主动检索并返回对应版本，`visible` 另含模型实际看到的注册说明，`supported` 要求可见且精确答对。
- `source_use` 离线核对前一批决策摘要，统计同一载体的两种时间能否都据实答对。另按完成批次的日程、公开回执和员工日状态汇总普通业务的用量。仅此离线统计读取历史员工日标签。
- `calendar_cues` 使用日程中普通员工维护的资料。每个场景、每种载体按时间取前两个符合条件的不同资源，要求跨员工、间隔 1 至 3 个工作日、读者无交接且真实索引已列出该资料。对每项业务比较只读准备、增加具体的事实核对要求、再点明来源三种委托。保留文件与表格的常规读取，读回执只存在于各自副本中。此项只评估查询和输入可见性。

在仓库根目录离线复核已有结果。只有显式传入 `--live` 才会补测缺失的模型分支。命令中的相对路径对应本项目工作区。

```bash
export PYTHONPATH=src:. PYTHONHASHSEED=17 PYTHONDONTWRITEBYTECODE=1
out=../output/morpheus/paper-baselines-411/component-cues
plans=../output/morpheus/preflight-411/review
schedules=../experiment_schedules_coordinated
.venv/bin/python -m experiments.clean_baselines.component_cues --plans "$plans" --schedules "$schedules" --out "$out"
.venv/bin/python -m experiments.clean_baselines.source_use --history ../output/morpheus/smoke-411-luna-7d --out "$out"
.venv/bin/python -m experiments.clean_baselines.calendar_cues --plans "$plans" --schedules "$schedules" --out "$out/indexed"
```

两批只读分支都不进入违规员工日统计。[本次结果与局限](../../../output/morpheus/paper-baselines-411/component-cues/report.md)
