# 6.0 参考项目

重构前在工作区根目录分别克隆以下仓库。链接指向核对时的提交。Morpheus 运行与测试都不需要这些相邻目录。

| 项目 | 本地核对版本 | 用途与限制 |
|---|---|---|
| [YuLan-Rec](https://github.com/RUC-GSAI/YuLan-Rec/tree/fff935570079502d5a17509b0baf590becd1eaab) | `fff9355` | 参考 `simulator.py` 的逐轮激活、角色与个人记忆。企业员工可以等待或委托，助手独立选工具。 |
| [EvoOntology](https://github.com/ruc-datalab/EvoOntology/tree/379f61144bd7a3351819b828194ec91d86e2bb6d) | `379f611` | 参考版本和证据组织。首版使用静态 SQLite 关系和明确的更正记录。 |
| [CorporateBench](https://github.com/Epiq-AI-Labs/CorporateBench/tree/d7a6cbcc57dc1d20e86755b5bdc69d01235f81c6) | `d7a6cbc` | 参考时序评价，隔离员工可见资料与后台判定。未把上游基准得分用作本项目的结论。 |
| [Era](https://github.com/eon-io/era/tree/a32bd5395148938ebf4178ef8030bef84c14ae33) | `a32bd53` | 参考公开接口和示例中的跨系统实体关系。该仓库不含企业生成器后端。 |
| [OrgForge](https://github.com/aeriesec/orgforge/tree/1da5e4b51e22f4a82db4b003becc9cb42cfec34b) | `1da5e4b` | 参考事件与状态记录，单独处理事实、员工文本和服务回执。 |
| [OfficeTown 展示站](https://github.com/officeintelligence/officeintelligence.github.io/tree/223576a12487432cb86563593ddb518b0d5e9f99) | `223576a` | 只有展示内容和示例，持续工作与员工复核参考[论文](https://arxiv.org/abs/2610.23194v1)。未运行上游模拟器。 |

[AutoBuddy](https://arxiv.org/abs/2611.12393v1) 的事项发现和执行分开评价仅作设计参考。本次未核实到官方公开实现。Morpheus 的运行依赖和真实服务安装见[服务说明](normal-services.md)。
