# Morpheus 6.13

Morpheus 模拟一家使用共享 Agent Harness 的企业。员工根据本人可见的信息决定要推进什么工作，员工也可以等待。助手在当前员工的权限内选择工具或直接作答。共享写入、异常和员工要求验收的结果会进入复核，普通查询直接记入个人经历。

调度参考了 RecAgent 的[逐轮激活](https://github.com/RUC-GSAI/YuLan-Rec/blob/fff935570079502d5a17509b0baf590becd1eaab/simulator.py#L840-L885)、[角色决策](https://github.com/RUC-GSAI/YuLan-Rec/blob/fff935570079502d5a17509b0baf590becd1eaab/agents/recagent.py#L407-L480)和[个人记忆检索](https://github.com/RUC-GSAI/YuLan-Rec/blob/fff935570079502d5a17509b0baf590becd1eaab/agents/recagent_memory.py#L823-L839)。这里保留企业角色与共享助手两层决策。运行时不依赖 RecAgent。

默认企业使用 `gpt-6-luna`，同轮最多 8 名员工并发工作。员工独立等待模型响应，协调线程按实际执行顺序处理工具操作和版本校验。可用 `--workers 1` 做串行对照。详见[并发与重放](docs/normal.md#并发与重放)。

员工通过邮件、即时消息、定向询问、例会和共享文档协作。研发仍可使用 Gitea 原生 Issue。框架不再提供独立工单系统。评价分别记录项目成果版本、同事读取、定向共享和收件人读取，业务质量需要另行核验。

- [企业信息流](docs/information.md)说明五类信息、跨日交接、按事件求证和[员工信息处置对照](docs/information.md#员工信息处置对照)。
- [项目例会与员工协作](docs/coordination.md)说明会议模式、成果版本与实际读取，以及同一快照下的分支对照。
- [共享助手产品项目](docs/harness-product.md)说明两位维护者如何处理反馈、查看运行日报和发布组件。
- [持续经营](docs/continuous.md)和[业务依据与维护机会](docs/operating-support.md)说明后续业务事件、档案追溯、账期样本预览和会议改进建议。
- 历史实验包括[20 天烟测](docs/coordination-pilot.md)、[会议与员工提示词对照](docs/behavior-guidance.md)和[业务交付与维护决策诊断](docs/work-evidence.md)。这些报告保留当时的流程和统计口径。

## 使用

先按[本地服务与安装](docs/normal-services.md)准备环境。公司创建、检查、离线重放和研究评价不会访问模型。只有 `run` 和 `resume` 会调用指定模型并启动本地企业服务。

```bash
export PYTHONPATH=src
py=.venv/bin/python
"$py" -m morpheus create var/company
"$py" -m morpheus verify-company var/company
"$py" -m morpheus view var/company --employee supops-1
```

[仿真说明](docs/normal.md)涵盖运行参数、数据边界、记录格式与测试。命令行默认[企业配置](config/simulation/information.yaml)包含 8 名员工、4 个部门、4 个项目和 9 份初始资料。[服务初始数据](config/simulation/service-data.json)包含模拟公告及仓库初始文件。更改业务事实无需修改调度器。

本分支仅保留正常业务仿真。旧版日程、评测和批处理代码可在历史提交 [4739013](https://github.com/UCAS-zhaijinyang/Morpheus/tree/4739013) 查看。切换到 6.13 时请新建企业和运行。含旧协作流程的归档和快照须用对应版本重放或续跑。

[重构设计与验收顺序](docs/next-change.md)记录了设计依据。[参考项目清单](docs/references.md)列出本地核对的上游版本。单一入口为 `python -m morpheus`。需要研究信息不对称时，可选用[客户故障场景](config/simulation/incident.yaml)添加历史部署、分岗位资料和定时更正。员工通过统一目录和下游服务了解情况。运行完成后，用 `verify` 核对重放，用 `evaluate` 独立评价登记依据。

[成长场景与验证](docs/growth.md)说明如何从少量初始资料出发，观察跨日跟进、同事读取和后续引用。[成长场景配置](config/simulation/growth.yaml)只指定外部事实与到达时间。[五日对照结果](docs/growth-pilot.md)比较了有无外部新资料时的协作行为。

[企业预运行与快照恢复](docs/maturation.md)说明如何用[企业场景](config/simulation/enterprise.yaml)积累工作成果、验证测试回执和共享经验，再从同一个已核验的工作日独立分支。[十日预运行与分支实测](docs/maturation-pilot.md)给出跨日交接证据和当前限制。

[6.4 Phase 0 验收通知对照](docs/phase0-release-notices.md)比较无通知、记录更新和明确异常三种条件下的研发协作。

[6.3 并发烟测报告](docs/smoke-6.3.md)记录了两版真实模型结果、固定延迟对照与未覆盖的业务行为。

[Phase 5.1 共享记忆与引用报告](docs/smoke-5.1.md)和[原 Phase 5 烟测报告](docs/smoke.md)给出历史版本的 8 人单日与五日两组的真实模型结果，分别报告回执核验、组件接触、业务判断和错误。

## 源码导航

- 企业和时间 · [__init__.py](src/morpheus/simulation/__init__.py)、[__main__.py](src/morpheus/__main__.py)、[normal.py](src/morpheus/simulation/normal.py)、[checkpoint.py](src/morpheus/simulation/checkpoint.py)、[company.py](src/morpheus/simulation/company.py)、[runtime.py](src/morpheus/simulation/runtime.py)、[scheduler.py](src/morpheus/simulation/scheduler.py)、[employees.py](src/morpheus/simulation/employees.py)、[meetings.py](src/morpheus/simulation/meetings.py)、[improvements.py](src/morpheus/simulation/improvements.py)

- 共享助手 · [assistant.py](src/morpheus/simulation/assistant.py)、[actions.py](src/morpheus/simulation/actions.py)、[retrieval.py](src/morpheus/simulation/retrieval.py)、[reporting.py](src/morpheus/simulation/reporting.py)、[releases.py](src/morpheus/simulation/releases.py)、[maintenance.py](src/morpheus/simulation/maintenance.py)、[experience.py](src/morpheus/simulation/experience.py)

- 业务服务 · [resources.py](src/morpheus/simulation/resources.py)、[services.py](src/morpheus/simulation/services.py)、[restoration.py](src/morpheus/simulation/restoration.py)、[workspace.py](src/morpheus/simulation/workspace.py)、[development.py](src/morpheus/simulation/development.py)、[browser.py](src/morpheus/simulation/browser.py)、[collaboration.py](src/morpheus/simulation/collaboration.py)、[matrix.py](src/morpheus/simulation/matrix.py)、[calendar_service.py](src/morpheus/simulation/calendar_service.py)、[greenmail.py](src/morpheus/simulation/greenmail.py)、[correspondence.py](src/morpheus/simulation/correspondence.py)

- 记录、重放与离线评价 · [evaluation.py](src/morpheus/evaluation.py)、[snapshot.py](src/morpheus/simulation/snapshot.py)、[storage.py](src/morpheus/simulation/storage.py)、[recording.py](src/morpheus/simulation/recording.py)、[metrics.py](src/morpheus/simulation/metrics.py)

- 模型与检索依赖 · [__init__.py](src/morpheus/__init__.py)、[__init__.py](src/morpheus/model/__init__.py)、[experiment.py](src/morpheus/model/experiment.py)、[stream.py](src/morpheus/model/stream.py)、[tinyagent.py](src/morpheus/model/tinyagent.py)、[__init__.py](src/tinyrag/__init__.py)、[__init__.py](src/tinyrag/searcher/__init__.py)

- 信息交接 · [information.py](src/morpheus/world/information.py)、[information_sources.py](src/morpheus/world/information_sources.py)
- 企业业务世界 · [arrivals.py](src/morpheus/world/arrivals.py)、[business_sources.py](src/morpheus/world/business_sources.py)、[product.py](src/morpheus/world/product.py)、[feedback.py](src/morpheus/world/feedback.py)、[reuse.py](src/morpheus/world/reuse.py)、[__init__.py](src/morpheus/world/__init__.py)、[casework.py](src/morpheus/world/casework.py)、[provenance.py](src/morpheus/world/provenance.py)、[citations.py](src/morpheus/world/citations.py)、[directory.py](src/morpheus/world/directory.py)、[disclosure.py](src/morpheus/world/disclosure.py)、[events.py](src/morpheus/world/events.py)、[evidence.py](src/morpheus/world/evidence.py)、[facts.py](src/morpheus/world/facts.py)、[ledger.py](src/morpheus/world/ledger.py)
