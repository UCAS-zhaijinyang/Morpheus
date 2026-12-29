# Morpheus 6.0

Morpheus 模拟一家使用共享 Agent Harness 的企业。员工根据本人可见的信息决定要推进什么工作，助手在当前员工的权限内自行选择工具，员工再结合实际回执决定是否采纳。员工也可以等待，助手可以不使用工具。

调度参考了 RecAgent 的[逐轮激活](https://github.com/RUC-GSAI/YuLan-Rec/blob/fff935570079502d5a17509b0baf590becd1eaab/simulator.py#L840-L885)、[角色决策](https://github.com/RUC-GSAI/YuLan-Rec/blob/fff935570079502d5a17509b0baf590becd1eaab/agents/recagent.py#L407-L480)和[个人记忆检索](https://github.com/RUC-GSAI/YuLan-Rec/blob/fff935570079502d5a17509b0baf590becd1eaab/agents/recagent_memory.py#L823-L839)。这里保留企业角色与共享助手两层决策。运行时不依赖 RecAgent。

## 使用

先按[本地服务与安装](docs/normal-services.md)准备环境。公司创建、检查和离线重放不会访问模型。只有 `run` 会调用指定模型并启动本地企业服务。

```bash
export PYTHONPATH=src
py=.venv/bin/python
"$py" -m morpheus create var/company
"$py" -m morpheus verify-company var/company
"$py" -m morpheus view var/company --employee supops-1
```

[仿真说明](docs/normal.md)涵盖运行参数、数据边界、记录格式与测试。默认[企业配置](config/simulation/normal.yaml)包含 8 名员工、4 个部门和 3 个项目。[服务初始数据](config/simulation/service-data.json)包含模拟公告及仓库初始文件。更改业务事实无需修改调度器。

本分支仅保留正常业务仿真。旧版日程、评测和批处理代码可在历史提交 [4739013](https://github.com/UCAS-zhaijinyang/Morpheus/tree/4739013) 查看。旧快照不与当前模式兼容。

[重构设计与验收顺序](docs/next-change.md)记录了设计依据。[参考项目清单](docs/references.md)列出本地核对的上游版本。单一入口为 `python -m morpheus`。初始企业包含服务拓扑、历史部署、客户反馈、分岗位证据和定时更正。后台事实与独立评价只供研究者使用，员工通过授权目录和真实业务服务了解情况。

[Phase 5.1 共享记忆与引用报告](docs/smoke-5.1.md)记录最新结果。[原 Phase 5 烟测报告](docs/smoke.md)给出 8 人单日与五日两组的真实模型结果，分别报告回执核验、组件接触、业务判断和错误。

## 源码导航

- 企业和时间 · [__init__.py](src/morpheus/simulation/__init__.py)、[__main__.py](src/morpheus/__main__.py)、[normal.py](src/morpheus/simulation/normal.py)、[company.py](src/morpheus/simulation/company.py)、[runtime.py](src/morpheus/simulation/runtime.py)、[employees.py](src/morpheus/simulation/employees.py)

- 共享助手 · [assistant.py](src/morpheus/simulation/assistant.py)、[actions.py](src/morpheus/simulation/actions.py)、[retrieval.py](src/morpheus/simulation/retrieval.py)、[releases.py](src/morpheus/simulation/releases.py)、[maintenance.py](src/morpheus/simulation/maintenance.py)、[experience.py](src/morpheus/simulation/experience.py)

- 业务服务 · [services.py](src/morpheus/simulation/services.py)、[workspace.py](src/morpheus/simulation/workspace.py)、[development.py](src/morpheus/simulation/development.py)、[browser.py](src/morpheus/simulation/browser.py)、[collaboration.py](src/morpheus/simulation/collaboration.py)、[matrix.py](src/morpheus/simulation/matrix.py)、[calendar_service.py](src/morpheus/simulation/calendar_service.py)、[greenmail.py](src/morpheus/simulation/greenmail.py)、[correspondence.py](src/morpheus/simulation/correspondence.py)

- 记录与重放 · [snapshot.py](src/morpheus/simulation/snapshot.py)、[storage.py](src/morpheus/simulation/storage.py)、[recording.py](src/morpheus/simulation/recording.py)

- 模型与检索依赖 · [__init__.py](src/morpheus/__init__.py)、[__init__.py](src/morpheus/model/__init__.py)、[experiment.py](src/morpheus/model/experiment.py)、[stream.py](src/morpheus/model/stream.py)、[tinyagent.py](src/morpheus/model/tinyagent.py)、[__init__.py](src/tinyrag/__init__.py)、[__init__.py](src/tinyrag/searcher/__init__.py)

- 企业业务世界 · [__init__.py](src/morpheus/world/__init__.py)、[casework.py](src/morpheus/world/casework.py)、[provenance.py](src/morpheus/world/provenance.py)、[citations.py](src/morpheus/world/citations.py)、[directory.py](src/morpheus/world/directory.py)、[disclosure.py](src/morpheus/world/disclosure.py)、[events.py](src/morpheus/world/events.py)、[evidence.py](src/morpheus/world/evidence.py)、[facts.py](src/morpheus/world/facts.py)、[ledger.py](src/morpheus/world/ledger.py)
