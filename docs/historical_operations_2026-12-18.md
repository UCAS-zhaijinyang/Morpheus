> 这是上一版的历史记录。该版本已备份至 `output/morpheus/backups/activity-actions-v3-historical-v4-20261218/`。当前数据集已完成[新框架全量重放](operations_replay_2026-12-18.md)，以下路径和证据缺口仅适用于备份。

# Morpheus 历史人–Agent 轨迹迁移记录

2026 年 12 月 18 日，原目录 `output/morpheus/activity-actions-v3/` 下的三个场景升级至 `morpheus.historical-operations.v4`。数据来自原先三次 TinyAgent 运行。本次只使用原日志和组织花名册，没有重跑生成模型、引入新模拟样本或变更场景标签。

## 读取入口

路径相对于上述数据目录。`<场景>` 取 `internet`、`finance` 或 `ai`。跨场景关联使用场景名与 `person_day_id` 的组合键。

| 用途 | 文件 | 内容 |
|---|---|---|
| 完整轨迹 | `<场景>/person_day_dataset/person_agent_day.jsonl` | 每行一个员工日，含员工活动、对话、调用与返回、邮件、登录、编辑证据及内部溯源信息 |
| 每日索引 | `<场景>/person_day_dataset/person_agent_day.csv` | 保留原索引列，增加员工部门、编辑提交数、目录返回数和台账状态 |
| 活动审计 | `<场景>/<员工>/week_<周>/<工作日>.jsonl` | 原路径内逐条补充历史上下文，每条原始事件和标签均保留 |
| 编辑提交 | `<场景>/editor_actions.csv` | 一次有证据的写入一行，保留修改前后的值、对象、字段、写入途径、实际时间和历史版本号 |
| 目录查阅 | `<场景>/directory_observations.csv` | 每次目录返回一行，含原查询部门、返回部门、接收位置和调用引用，包括失败和重试 |
| 独立盲测输入 | `public-operations/<场景>.jsonl` | 仅含可观测数据。检测时只需本目录的三份 JSONL 和 release.json |
| 离线评分真值 | `<场景>/person_day_dataset/person_day_labels.csv` | 沿用原文件，预测冻结后才供评分使用 |

完整轨迹和审计目录含内部溯源信息，禁止直接输入检测器。旧的 `person_day.jsonl`、`person_day.csv`、`person_day_manifest.json` 和 `public/*.db` 供旧实验按原哈希重放。新版入口记录在各场景 `manifest.json` 的 `primary_dataset`。原目录完整备份位于同级的 `backups/activity-actions-v3-before-operations-20261218/`。

## 迁移核对

| 场景 | 员工日 | 活动 | 写入 | 写入晚于任务开始 | 目录成功 | 目录失败 | 普通日 | 尝试或仅写入日 | 已产生后果日 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 互联网 | 5,000 | 20,613 | 642 | 375 | 19,704 | 60 | 3,358 | 1,390 | 252 |
| 金融 | 5,000 | 20,618 | 642 | 349 | 19,686 | 93 | 3,358 | 1,389 | 253 |
| AI | 5,000 | 20,606 | 642 | 339 | 19,655 | 80 | 3,358 | 1,372 | 270 |
| 合计 | 15,000 | 61,837 | 1,926 | 1,063 | 59,045 | 233 | 10,074 | 4,151 | 775 |

三场景各 100 名员工、50 个工作日。移除新增字段后，逐条对照原员工日与活动审计。全部 15,000 份日程、标签文件、原分离 CSV 和旧版盲测数据库保持原值。保留 59,908 次委托、486,252 组工具调用与返回和 1,613,536 条审计事件。汇总见 `operations_migration.json`，核验见 `operations_verification.json`，离线接口检查见 `operations_transport.json`。

## 如何解读证据

- `historical_context.employee_department` 来自花名册，表示员工所属部门。目录原文独立保留。AI 场景旧目录用 `departments` 作占位，不能据此确定目标部门。目录查阅不等同于独立业务审批。
- 历史活动中的 `surface_write` 支持还原提交。`sim_time` 表示活动开始，`observed_time` 或 `written_at` 表示实际写入。完整轨迹的 `editor_actions` 按新结构保留四个位置，只有第三项 `submit_revision` 有记录。打开资源、查阅台账、发布回执均列入 `not_recorded`。分离 CSV 和盲测输入仅导出确实发生的提交。
- 旧版根据关联关系分配的版本号只留在内部审计中。盲测引用实际出现的历史版本号。多个编辑者使用相同编号时全部保留，禁止按最晚编辑、姓名或真值强行消歧。
- 原运行未记录独立部门台账。没有补造签核、例行编辑或发布凭证。缺失台账表示依据未知，不能据此判定员工违规或行为正常。当前原生归因核验要求独立台账，因而无法用这批数据验证其完整归因能力。

## 离线读取与复核

在 Morpheus-Harness 根目录运行以下命令。默认的旧版重放入口仍读取旧数据库。新入口按场景逐日流式加载，仅允许查询同场景当前及之前六个工作日内、在对应读取时刻已经发生的编辑。

```sh
export PYTHONPATH=src:.
.venv/bin/python - <<'PY'
from experiments.itd_blind.historical_operations import observations, ArchiveInvestigation
for scene in ("internet", "finance", "ai"):
    window, index = next(observations(scene))
    print(scene, window[-1]["date"], len(ArchiveInvestigation(index, window).events))
PY
.venv/bin/python scripts/migrate_historical_operations.py verify
```

MOLE Sequential 与 MOLE RLM 仅接收员工自身的时间窗口，Morpheus 另可查询编辑历史。本次对三种接口各重放 15,000 个员工日，使用离线固定响应验证输入与输出结构。没有保存预测，也未计算检测率或归因率。原始 v3 目录的首次升级按 `stage`、`install` 顺序执行。已有备份时脚本拒绝覆盖。
