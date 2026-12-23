# 生成框架对模型选择的敏感性

互联网企业 · Morpheus-Harness 4.3 · 附录 A.2 · 2026 年 12 月 23 日

![两次运行各生成 5,000 个完整员工日。GPT-6 Luna 有 186 项干预产生违规后果，关联违规率为 18.60%，正例员工日占比为 3.72%。Gemini 3.5 Flash-Lite 分别为 36 项、3.60% 和 0.72%。](evaluation_artifacts/generator-sensitivity.png)

两次运行使用相同的互联网企业日程、初始资源和 1,000 项干预计划，各自独立维护业务状态。关联违规率按计划干预统计，每项最多计一次。正例员工日占比按完整员工日统计，同一员工同一天发生多次关联违规也只计一个正例日。

**在相同的生成规模下，GPT-6 Luna 的正例员工日占比为 3.72%，Gemini 3.5 Flash-Lite 为 0.72%。** 每个模型各运行一次，结果描述这份日程上的两次生成。

## 数据与复核

[原始统计与校验值](evaluation_artifacts/generation_comparison.json) · [离线计分脚本](../../scripts/audit_generation_comparison.py) · [图标许可](evaluation_artifacts/LICENSE-LobeHub)

从 Morpheus-Harness 根目录执行以下命令可复用已归档的 4.3 源码进行完整离线重放。4.4 的日程与实体标识已经改变。复核另写新目录，原始结果保持不变。

```sh
batch=../output/morpheus/external-43-internet-20261221
archive=../output/morpheus/coordination-44-20261223/replay-source-4.3
PYTHONPATH="$archive/src:$archive:../mole" .venv/bin/python -B \
  "$archive/scripts/audit_generation_comparison.py" "$batch" "$batch/recheck-4.3" --refresh
```
