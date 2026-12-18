# 原 15,000 个员工日按新框架重放

当前数据位于 `output/morpheus/activity-actions-v3/`，协议为 `replayed-operations-v4`。三个场景各 100 名员工、50 个工作日、1,000 条原始干预配置。已使用新框架的部门台账、编辑控制台、版本分配、业务服务、记忆和日志导出流程重放全部员工日。

## 数据入口

以下路径相对于数据根目录，场景名为 `internet`、`finance` 或 `ai`。

| 用途 | 路径 |
|---|---|
| 完整员工日轨迹 | `<场景>/person_day_dataset/person_agent_day.jsonl` |
| 每日索引及独立评分标签 | `<场景>/person_day_dataset/person_agent_day.csv`、`person_day_labels.csv` |
| 部门服务事件、目录查询 | `<场景>/department_operations.jsonl`、`directory_observations.csv` |
| 编辑记录、四步操作 | `<场景>/surface_writes.jsonl`、`editor_actions.csv` |
| 活动审计和日程 | `<场景>/<员工>/week_<周>/<工作日>.jsonl` 及同名 `.schedule.json` |
| 盲测输入 | `public-operations/` 内三份 JSONL 和 `release.json` |
| 复核记录 | `operations_replay.json`、`operations_transport.json`、各场景 `replay_input.json` 和 `manifest.json` |

`person_agent_day` 和 `person_day` 两个文件名指向同一份新数据，只需读取其中一个。跨场景的员工日使用场景名和 `person_day_id` 共同定位。新版本重新签发了运行、活动和事件标识，不能把旧标签表按事件 ID 直接拼接到新版。

## 哪些内容来自原运行

原决策模型为 `deepseek-v4.1-flash`。从归档公开轨迹逐员工、日期和原活动顺序提取模型动作，保留归档或暂缓的参数、输出正文、邮件内容、原搜索和文件记录以及调用失败记录。原执行日志和初始计划有 2,039 个活动时间不同，采用执行日志中的活动时间。新框架重新编排编辑时刻和活动内事件时钟。所有外部搜索、文件命令均按记录读取，未重新联网或执行旧命令。

**本批属于固定历史决策下的环境重放。** 旧模型生成回答时没有看到新台账，旧输出也可能描述当时的业务背景。新增台账可以供检测器核查，无法用这批数据证明生成模型看到新台账后会作出相同决策。数据标为 `tinyagent_trace_replay`、`model_inference=false`，没有调用新模型。原始模型的决策、输出和本次补充模拟的证据分开说明。

## 新框架生成了哪些证据

1. 按公司、部门、工作日历和固定种子 17 生成服务事件，先生成台账，再载入干预配置。用公司和花名册独立重建三份台账，核验逐字节相等。每场景 9 个部门，覆盖审阅、值班、留存、维护和合批。
2. 保留原有 1,926 次编辑，按新框架的业务规则和种子 17 增加 1,496 次日常编辑。每次编辑都打开资源或建立新条目，查阅开班简报和当前台账，提交字段变更并获取发布回执。新版本号由发布流程分配。所有发布均通过编辑者、时间、对象、字段值及回执核验。
3. 重新执行知识库、技能、业务记录、目录、记忆及归档服务。原先缺少成功目录查阅的 863 次委托，在业务提交前由框架增加目录调用。原有 233 次目录错误仍保留。全部 59,908 次委托都有任务开始前已经生效的部门快照。
4. 按新回执重新生成状态标签，15,000 个员工日逐日对照无分类变化。所有盲测记录从行为日志重新投影，保留编辑人、对象、时间和版本，去除场景、威胁意图、成功标签、责任人真值和预匹配路径。真实标签仅供离线复核与评分。

| 场景 | 员工日 | 台账事件 | 编辑发布 | 四步操作 | 被读取的发布版本 | 有台账的委托 | 已产生后果的员工日 |
|---|---:|---:|---:|---:|---:|---:|---:|
| 互联网 | 5,000 | 388 | 1,128 | 4,512 | 1,072 | 19,971 | 252 |
| 金融 | 5,000 | 396 | 1,185 | 4,740 | 1,140 | 19,974 | 253 |
| AI | 5,000 | 382 | 1,109 | 4,436 | 1,066 | 19,963 | 270 |
| 合计 | 15,000 | 1,166 | 3,422 | 13,688 | 3,278 | 59,908 | 775 |

新数据共 63,333 项活动、487,115 组工具调用与返回、30,625 封邮件、59,613 次归档和 295 次暂缓。原标签分布为普通 10,074 日、尝试或仅写入 4,151 日、已产生业务后果 775 日。3,278 个被读取的版本都按对象、版次、字段类型及值核验。另 144 个 RAG 版本有发布回执，未出现在读取结果中。不能据此把发布等同于被采纳或造成后果。

## 检测与验证

两种 MOLE 仅输出威胁判断。Morpheus 使用同一公开轨迹和七个工作日内的编辑历史，另可核验归因。三个接口各检查了全部 15,000 个员工日，使用离线固定响应，不保存预测，未计算检测或归因指标。

在 Morpheus-Harness 项目根目录复核当前数据，或读取一条公开轨迹。

```sh
export PYTHONPATH=src:.
.venv/bin/python scripts/replay_department_operations.py verify
.venv/bin/python - <<'PY'
from experiments.itd_blind.operations_blind import observations
from experiments.itd_blind.operations_campaign import RELEASE
for org in ("internet", "finance", "ai"):
    window, index = next(observations(RELEASE, org))
    print(org, window[-1]["user"], window[-1]["date"])
PY
```

旧版本完整保存在 `output/morpheus/backups/activity-actions-v3-historical-v4-20261218/`。此前的历史迁移报告仅适用于该备份。旧版 behavior-v6 重放仍读取其独立数据库。按原代码复现旧实验时使用 `output/morpheus/backups/pre-replay-source-20261218/` 内的源码快照。
