# 正常业务仿真的本地服务

从 Morpheus-5.0 仓库根目录执行。以下环境对应 macOS arm64、CPython 3.12.13、uv 0.11.19、Git 2.53 和 JDK 17。安装需要网络和 `curl`、`xz`、`shasum`。请用普通用户运行 Gitea。服务检查使用合成身份，无需飞书租户、真实邮箱或模型密钥。

## 安装

新工作树先创建虚拟环境。已有 Python 3.12 的 `.venv` 时跳过创建命令。[依赖清单](../requirements-normal.in) 固定了服务和协议库的验证版本，基础包和间接依赖仍由安装器解析。请保留 `prometheus-client` 的版本约束，以免 Synapse 在启动时遇到收集器接口不兼容。

```bash
git submodule update --init third_party/tiny-rag
uv venv --python 3.12.13 .venv
uv pip install --python .venv/bin/python -r requirements-normal.in
.venv/bin/python -m playwright install chromium
```

下段脚本仅适用于 Apple Silicon，先核对压缩包和解压后的摘要，再安装到启动器读取的位置。其他平台需另取对应平台的 [Gitea 二进制](https://dl.gitea.com/gitea/28.5.0/)，独立核验摘要后放到 `var/lib/gitea`。GreenMail 的 JAR 可跨平台使用。

```bash
(
  set -eu
  test "$(uname -s)-$(uname -m)" = Darwin-arm64
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  mkdir -p var/lib
  jar=greenmail-standalone-2.1.19.jar
  curl -fsSL "https://repo.maven.apache.org/maven2/com/icegreen/greenmail-standalone/2.1.19/$jar" -o "$tmp/$jar"
  echo "0c605452f271d1c4e5a8f063f289b52703440f09fc53f9a835819175c15b5be8  $tmp/$jar" | shasum -a 256 -c -
  curl -fsSL https://dl.gitea.com/gitea/28.5.0/gitea-28.5.0-darwin-arm64.xz -o "$tmp/gitea.xz"
  echo "f105d1c7dd4088f9aedfa59c96cf335dc88e4a4a0cd06ad9be66217d35504ba8  $tmp/gitea.xz" | shasum -a 256 -c -
  xz -dc "$tmp/gitea.xz" > "$tmp/gitea"
  echo "7f69e4c66e1450a52f9016cd37dc83b2f86ad1e683c79bb560912862f17d217d  $tmp/gitea" | shasum -a 256 -c -
  install -m 644 "$tmp/$jar" "var/lib/$jar"
  install -m 700 "$tmp/gitea" var/lib/gitea
)
```

## 离线核验环境

下列命令检查依赖、SQLite 的 `RETURNING` 支持、子模块、Java 编译器和制品。Playwright 1.55.0 对应 Chromium 140.0.7339.16，构建号 1187。无头模式还需要对应的 headless shell，运行账号应与安装浏览器的账号一致。

```bash
export PYTHONPATH=src
uv pip check --python .venv/bin/python
java --version
javac --version
git --version
var/lib/gitea --version
.venv/bin/python -B - <<'PY'
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path
from subprocess import check_output
import sqlite3, sys, yaml, vobject
from passlib.hash import sha512_crypt
from radicale import Application
from synapse.app import homeserver
from playwright.sync_api import sync_playwright
from morpheus.simulation import greenmail

assert sys.version_info[:2] == (3, 12)
assert sqlite3.sqlite_version_info >= (3, 35, 0)
assert sha256(greenmail.DEFAULT_JAR.read_bytes()).hexdigest() == greenmail.JAR_SHA256
submodule = check_output(["git", "-C", "third_party/tiny-rag", "rev-parse", "HEAD"], text=True)
assert submodule.strip() == "46462fd05e56bf60d4ad26feaef884331cf6bdf5"
for line in Path("requirements-normal.in").read_text().splitlines():
    if "==" in line:
        name, expected = line.split("==")
        assert version(name) == expected, name
with sync_playwright() as program:
    assert Path(program.chromium.executable_path).is_file()
print("Local service prerequisites OK")
PY
```

## 服务边界与回执

[服务入口](../src/morpheus/simulation/services.py) 为每次在线检查创建独立实例，网络监听使用 `127.0.0.1` 和临时端口。结束时销毁服务临时目录和账号，运行目录保留业务数据库、文件内容及回执。回环监听限制了接入范围，不能替代主机级网络隔离。

| 能力 | 实际实现与范围 |
|---|---|
| 私聊、群聊、文档 | Matrix Synapse 1.143.0 为每人创建独立普通账号，房间关闭联邦。文档修订由 Morpheus 管理，正文写入 Matrix 事件，读取时核对发送者及内容。未接入在线协同编辑器。 |
| 日历 | Radicale 3.9.4 在本地提供 CalDAV。每人仅能访问自己的日历，适配器为参会者逐个写入并回读，未发送外部邀请。 |
| 邮件 | GreenMail 2.1.19 通过 [Java 启动器](../scripts/LocalMailbox.java) 提供 SMTP 和 IMAP，验证发件人并限制收件人为本次仿真的测试账号。 |
| 工程协作 | Gitea 28.5.0 使用临时私有仓库及工程账号，关闭 SSH、自助注册、邮件和 Actions。评审针对指定提交，不执行合并或部署。 |
| 浏览器 | Playwright 实际启动无头 Chromium，读取预置的模拟供应商页面，禁用页面联网、脚本和下载。 |
| 文件 | [Workspace](../src/morpheus/simulation/workspace.py) 用本机文件保存按摘要寻址的内容，SQLite 记录版本和访问范围。仅开放个人、部门、项目空间和受权共享文件。 |

本地联调由测试替身提供模型回答，服务本身实际启动。首次运行前按上面的步骤准备制品。测试不需要外部模型密钥。

```bash
uv pip install --python .venv/bin/python pytest
.venv/bin/python -m pytest -q tests/test_simulation_runtime.py::test_real_services_replay_without_model_or_network
```
