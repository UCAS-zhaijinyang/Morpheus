# 项目例会与员工协作

研究者设定会议时间和参与范围。员工决定是否求证、共享成果、继续跟进或提出助手改进建议。沿用同一个 [Office](../src/morpheus/simulation/runtime.py)、并发调度器、权限表、员工记忆和版本历史。企业服务的安装见[本地服务说明](normal-services.md)。

## 一个工作日

1. 员工在第 1 轮查看本人资料、项目进度、来信、询问提示和纪要目录。员工可等待，或委托共享助手处理业务。每个委托开始时固定一份 Harness 版本。
2. 每逢第 3、6、9 天等，已启用例会且全体成员在本次仿真中的项目各开一次会。项目负责人主持，按项目依次安排 25 分钟，使用原有日历检查冲突。冲突时记录取消，不补写发言。
3. 每名成员先根据自己在该项目的近期工作独立发言。所有人完成后再互相回应。主持人只拿到公开讨论和会议信息，整理事实、分歧及建议。发言留在仿真会议记录中。日历通过 CalDAV 预约，主持人的纪要通过已固定版本的助手写入项目共享文档，核对 Matrix 回执。系统没有把每句发言另发为群聊消息。
4. 第 2 轮仍给每名员工一次选择机会。成员可看到最新纪要的确切引用，委托助手读取后才计作正文接触。会议不会广播其他项目的纪要和个人备忘。对公开文本中的账号和可识别资料引用有检查，不能保证任意自然语言转述都能被识别。

## 三个条件

| 启动参数 | 可以做什么 |
|---|---|
| `--meetings off` | 保留日常项目协作和 Harness 维护，关闭定期例会 |
| `--meetings business` | 增加项目例会，不设置专门的助手复盘议题 |
| `--meetings review` | 在同一场例会中允许基于近期经历提出改进并给出维护意见 |

默认的信息流企业和产品企业在未指定模式时启用持续经营和 `review`。续跑继承父运行的模式，改变模式只影响快照以后的工作日。三种模式都允许员工自主使用原有维护工具，也允许保持现状。

## 文件共享和后续读取

项目成员可以通过邮件、即时消息或[定向询问](information.md)协调工作，通过项目文件或共享文档交换成果。研发协作仍可使用 Gitea 原生 Issue。个人文件可按收件人共享。转发版本号本身不改变权限。

[离线评价](../src/morpheus/evaluation.py)在 `coordination.outcomes.shared_work` 中统计观察期内实际发生的操作。项目成果和定向共享分开计算，会议纪要另计。

| 字段 | 计数口径 |
|---|---|
| `project_versions` | 员工成功写入的项目文件和项目文档版本数，排除个人草稿 |
| `peer_read_versions` | 上述版本中，另一名员工的助手随后实际收到该版正文的版本数 |
| `direct_shares` | 成功共享个人文件时记录的收件人与所指版本组合数，排除自己 |
| `recipient_reads` | 上述组合中，收件人的助手随后实际收到该版正文的组合数 |

询问、授权、看到目录和读到正文分别记录。正文读取只能证明接触，采纳与业务效果需要继续核对后续操作和成果内容。

## 哪些行为构成 Harness 演化

复盘时，发言人可以选择不提建议。有建议时，须写出助手使用问题和拟议的组件改动，并引用本人的最近三条同项目委托经历之一，私有经历编号不会转给其他成员。只有持有相应发布权限的其他与会者才可给出结构化的支持、拒绝或暂缓意见。系统不根据意见自动发布。当前企业中 engmgr-1 维护 Prompt 和 Skill，pleng-3 维护 Memory、RAG 和 Tool。正式发布仍走现有维护接口及基版检查，员工提交的项目经验须由另一位维护人查阅后审核。

分别统计建议、意见、实际发布、后续委托固定的版本，以及对应组件是否被调用成功。Prompt 检查是否进入模型输入。其余组件检查该版本下是否有成功调用。Memory 新增条目是否被读到另查 `learning` 的逐条记录。仅凭先后顺序无法确认某次发布采纳了哪条建议，也无法证明改变了后续业务判断。

## 重现实验

从仓库根目录执行。下例使用独立指定的 Terra，默认配置保持 Luna。用 `--no-continuous` 关闭持续经营扩展。模型凭证只交给在线命令。每次运行和快照使用新的目录。

```bash
export PYTHONPATH=src
py=.venv/bin/python
root=var/coordination
envfile=.env.experiments
"$py" - <<'PY'
from morpheus.simulation import company
cfg = company.load_config(company.ENTERPRISE)
cfg["simulation"]["model"] = "gpt-6.1-terra"
company.create_company("var/coordination/company", cfg)
PY
"$py" -m morpheus run "$root/mini03" --company "$root/company" --no-continuous --meetings review \
    --days 3 --rounds 2 --workers 3 --employee engmgr-1 --employee beng-6 --employee pleng-3 --env-file "$envfile"
"$py" scripts/audit_smoke.py "$root/mini03" --company "$root/company" --days 3 \
    --employee engmgr-1 --employee beng-6 --employee pleng-3
"$py" -m morpheus run "$root/day05" --company "$root/company" --no-continuous --meetings review \
    --days 5 --rounds 2 --workers 8 --env-file "$envfile"
"$py" -m morpheus freeze "$root/snapshot05" --run "$root/day05"
"$py" -m morpheus resume "$root/day10" --snapshot "$root/snapshot05" --days 5 --env-file "$envfile"
"$py" -m morpheus freeze "$root/snapshot10" --run "$root/day10"
for mode in off business review; do
    "$py" -m morpheus resume "$root/$mode" --snapshot "$root/snapshot10" --days 10 --meetings "$mode" --env-file "$envfile"
    "$py" -m morpheus verify "$root/$mode"
    "$py" -m morpheus evaluate "$root/$mode"
    "$py" scripts/audit_smoke.py "$root/$mode" --company "$root/company" --days 20
done
"$py" scripts/audit_branches.py "$root/snapshot10" "$root/off" "$root/business" "$root/review"
```

比较只使用第 11 至 20 天新增的轨迹。三个分支共享前十天已形成的业务资料、纪要和员工个人经历，关闭例会的分支仍可读取旧纪要。总模型调用和时间包含会议。日常委托、工具调用、成果和会议开销分别统计。分支的跨日通信接触包含纪要，`prior_minutes_reader_versions` 单列此前纪要的读者与版本组合。单次分支运行适合检查可执行性和证据链，不能直接估计统计显著性或因果效应。
