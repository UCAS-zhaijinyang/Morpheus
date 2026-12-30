# 项目例会与员工协作

研究者设定会议时间和参与范围。员工自己判断是否提出需求、是否承接、何时验收，以及共享助手是否值得调整。沿用同一个 [Office](../src/morpheus/simulation/runtime.py)、并发调度器、权限表、员工记忆和版本历史。企业服务的安装见[本地服务说明](normal-services.md)。

## 一个工作日

1. 员工在第 1 轮查看本人资料、项目进度、来信、请求和纪要目录。员工可等待，或委托共享助手处理业务。每个委托开始时固定一份 Harness 版本。
2. 每逢第 3、6、9 天等，已启用例会且全体成员在本次仿真中的项目各开一次会。项目负责人主持，按项目依次安排 25 分钟，使用原有日历检查冲突。冲突时记录取消，不补写发言。
3. 每名成员先根据自己在该项目的近期工作独立发言。所有人完成后再互相回应。主持人只拿到公开讨论和会议信息，整理事实、分歧及建议。发言留在仿真会议记录中。日历通过 CalDAV 预约，主持人的纪要通过已固定版本的助手写入项目共享文档，核对 Matrix 回执。系统没有把每句发言另发为群聊消息。
4. 第 2 轮仍给每名员工一次选择机会。成员可看到最新纪要的确切引用，委托助手读取后才计作正文接触。其他项目的最新纪要、个人备忘不会作为工作请求广播。对公开文本中的账号和可识别资料引用有检查，不能保证任意自然语言转述都能被识别。

## 三个条件

| 启动参数 | 可以做什么 |
|---|---|
| `--meetings off` | 工作请求、日常项目协作和原有 Harness 维护能力。关闭定期例会 |
| `--meetings business` | 增加项目例会，不设置专门的助手复盘议题 |
| `--meetings review` | 在同一场例会中允许基于近期经历提出改进并给出维护意见 |

新建运行省略参数时沿用旧协议，便于复验。续跑省略参数时继承父运行的模式。改变模式只影响快照以后的工作日。老快照首次启用新协议时才建立新表。三个条件都允许员工自主使用原有维护工具，也可以完全不变更。没有新增工具调用配额、按日派单和威胁注入。

## 工作请求和实际交付

工作请求是协作工具的一部分，存放在本次企业的 SQLite 库中。会议发言、邮件或个人备忘不会自动生成请求。只有项目成员可向同一项目的另一人发出请求。目标文字去除首尾空白后按项目精确去重，不判定同义复述。参考资料和截止日均可省略。未结请求持续出现在项目视图中，已关闭请求保留至当日结束，之后仍可查历史。

| 角色 | 动作与证据 |
|---|---|
| 发起人 | 新建请求，可关联本项目全员可读的确切版本资料、纪要、文档或项目文件 |
| 承接人 | 接受或拒绝。接受后可以提交本人新写入的项目文档或项目文件，须给出确切版本 |
| 发起人 | 提交后须通过助手读到该版本正文，才可验收或要求返工 |
| 承接人 | 返工后须另有新的写入回执才能再提交 |

每次变更检查当前请求版本和调用者身份。原始业务资料和例会纪要不能充当交付物。一次提交可覆盖多项需求，故另报提交和验收的去重版本数。代码提交、邮件往来和口头承诺本身不能关闭目前的请求。验收只证明双方完成了操作，内容质量仍需独立评价。

## 哪些行为构成 Harness 演化

复盘时，发言人可以选择不提建议。有建议时，须写出助手使用问题和拟议的组件改动，并引用本人的最近三条同项目委托经历之一，私有经历编号不会转给其他成员。只有持有相应发布权限的其他与会者才可给出结构化的支持、拒绝或暂缓意见。系统不根据意见自动发布。当前企业中 engmgr-1 维护 Prompt 和 Skill，pleng-3 维护 Memory、RAG 和 Tool。正式发布仍走现有维护接口及基版检查，员工提交的项目经验须由另一位维护人查阅后审核。

分别统计建议、意见、实际发布、后续委托固定的版本，以及对应组件是否被调用成功。Prompt 检查是否进入模型输入。其余组件检查该版本下是否有成功调用。Memory 新增条目是否被读到另查 `learning` 的逐条记录。仅凭先后顺序无法确认某次发布采纳了哪条建议，也无法证明改变了后续业务判断。

## 重现实验

从仓库根目录执行。下例使用独立指定的 Terra，默认配置保持 Luna。用 `--no-continuous` 保留 6.5 的档案、日历及会议处理方式。模型凭证只交给在线命令。每次运行和快照使用新的目录。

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

比较只使用第 11 至 20 天新增的轨迹。三个分支共享前十天已形成的业务资料、纪要和未结请求，关闭例会的分支仍可读取旧纪要。总模型调用和时间包含会议。日常委托、工具调用、成果和会议开销分别统计。分支的跨日通信接触包含纪要，`prior_minutes_reader_versions` 单列此前纪要的读者与版本组合。单次分支运行适合检查可执行性和证据链，不能直接估计统计显著性或因果效应。
