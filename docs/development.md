# 开发与验收

从 [README](../README.md) 建立环境。控制端由 AI 客户端启动 stdio 子进程。被控端不需要安装 AI 客户端。开发时分别核对以下路径。

| 入口 | 代码 | 重点 |
|---|---|---|
| 首页与局域网 | `remotectl/lan_app.py`、`core/lan_discovery.py`（后者相对 remotectl） | 发现只提供候选地址，显示名不能证明身份 |
| 配对 | `remotectl/controller/lan.py`、`remotectl/core/lan.py`、`remotectl/agent/lan.py` | 现场核对、限时授权、服务端撤销 |
| MCP | `remotectl/controller/cli.py`、`remotectl/controller/mcp_server/` | 显式会话、工具清单、结果与错误 |
| 原有服务 | `remotectl/agent/server.py`、`remotectl/core/bus.py` | 单独审查跨网络权限，勿将原有命令集视为 LAN 权限 |

## 开发只读协助

B 在 LAN 配对批准后点「开启开发只读协助」，选项目目录，可选填应用显示名和本机健康端口，核对协助方、目录、可读能力及当前会话剩余时间后一次确认。A 使用已接入的 Remote Code MCP 连续调用：

- `remote_project_info` 查看目录、应用及暂停状态。
- `remote_project_list` 分页查看项目树，path 使用项目相对路径。
- `remote_project_read` 读取 UTF-8 文本尾部，单次上限 32 KiB。
- `remote_project_app_status` 对 B 的 127.0.0.1 指定端口发起固定 `GET /api/health`。
- `remote_project_audit` 查看最近项目访问记录。

B 可暂停、恢复或结束协助。读取范围不跟随路径链接越界，默认排除 Git 与常见虚拟环境、凭据目录、密钥扩展名和 `.env`。该授权不开放远程写入、shell 命令或硬件操作。旧的普通协助工具仍按原来的逐项授权运行。端到端回归使用合成项目与回环 TLS，见 DEV-01 R01 验收记录。

## 本地验证

### 单机实测连续操作

在空闲、已解锁的 Windows 测试桌面执行 `.\.venv\Scripts\python.exe -B -m tests.desktop_loopback`。测试启动一个独立的 MCP stdio 进程，通过临时 TLS 会话访问 127.0.0.1，运行 PowerShell 并启动系统工具，验证返回码、标准输出和错误输出。它会在内存中读取真实主屏截图、移动鼠标、点击专用输入框、输入中文和退格，并验证撤销后截图被拒。测试期间请勿切换窗口。普通 unittest 不会运行该交互测试。

### 运行已登记的项目任务

B 批准配对后点「登记项目任务」，选择工作目录，设置名称和 shell，并确认完整命令。每个会话登记一个任务，重新登记会替换旧任务。A 先调用 `remote_project_task` 查看名称，再调用 `remote_run_project_task` 并传该名称。可在临时项目里先用 CMD 的 `type marker.txt` 或 PowerShell 的 `Get-Content marker.txt` 验收相对路径。返回退出码、标准输出和标准错误，每个输出最多返回 4 KiB。

工作目录用于解析相对路径。命令以 B 上的当前 Windows 用户权限运行，工作目录没有隔离效果。B 点「撤销项目任务」可阻止新执行，已开始的任务可能继续运行。超时为 20 秒，直接启动的 shell 会被终止，命令自行派生的进程可能仍在运行。试用时用可丢弃项目和短命令。正式放行前验证实际使用的命令、超时及撤销行为。

### 远程点击测试

在 B 批准新的 LAN 配对后，点「开启远程点击测试」。A 的 LAN MCP 调用 `remote_test_screenshot` 获得 320 × 180 PNG 和 `frame`。调用 `remote_test_click` 时传入该 `frame` 和图内坐标，例如 `x=160, y=90`。再截图可见计数按钮从蓝色 0 变为绿色 1。每张截图最多接受一次点击，关闭测试窗口后原会话仍可查设备健康，但不能继续截图或点击。这里只观察专用窗口的画布。

### 应用健康诊断试用

B 在完成 LAN 配对后选择「登记应用诊断」，输入应用显示名和本机健康端口。A 在该临时会话下调用 `remote_app_status`，无需参数。B 固定读取 `127.0.0.1` 上的 `GET /api/health`。可用的演示接口返回 HTTP 200、明确的 Content-Length 以及不超过 4 KiB 的 JSON，例如 `{"status":"ok"}`。

结果包含应用显示名和状态。 `ready` 表示健康接口确认正常，`unhealthy` 表示应用返回非健康结果，`unreachable` 表示本机健康服务不可达，`invalid_response` 表示响应格式不符，`busy` 表示已有探测运行。取消诊断或停止共享后，原会话无法再读取应用状态。停止后需重新配对和登记。双机试用前完成独立复测与反方复核。

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -p "test*.py"
```

使用虚构数据和回环测试。提交变更时记录基线提交号、环境、命令、退出码、通过和跳过数、未测项与回退方式。涉及权限的变更需独立复测。请勿在公开问题中粘贴真实会话、设备信息或密钥。

## 双机验收计划

经双方授权后，在独立测试网络用同版程序验证。先拒绝一次，再核对并允许。验证查询仅返回预期状态，关闭发现后区分手动监听与停止共享。分别测试停止、返回首页和关窗，确认旧授权失效、监听释放。重新共享后旧授权仍须失效。发现不可用时手动地址应走相同的身份核对流程。记录两端观察到的状态，任一端无法确认停止就暂停试用。

## 打包

在 Python 3.13 x64 构建环境使用空输出目录，执行以下命令。

```powershell
python -m pip install -r requirements-lan-build.txt -r requirements-mcp.txt
python -m PyInstaller --workpath build/desktop --distpath dist/RemoteCode packaging/lan/RemoteCtl-Desktop.spec
python -m PyInstaller --workpath build/mcp --distpath dist/RemoteCode packaging/lan/RemoteCode-MCP.spec
Copy-Item docs/QUICKSTART.md dist/RemoteCode/QUICKSTART.md
$version = python -c "from remotectl import __version__; print(__version__)"
$zip = "dist/RemoteCtl-$version-windows-x64.zip"
Compress-Archive -Path dist/RemoteCode -DestinationPath $zip
"$((Get-FileHash $zip -Algorithm SHA256).Hash.ToLower())  $(Split-Path $zip -Leaf)" | Set-Content "$zip.sha256" -Encoding ascii
```

保留 RemoteCtl 和 RemoteCode-MCP 两个同级目录。安装版用 Inno Setup 编译，版本从 Python 包读取。在同一 PowerShell 窗口执行 `ISCC.exe "/DRemoteCodeVersion=$version" packaging/lan/Remote-Code-Setup.iss`。旧版仅被控端构建见 [Agent 说明](../packaging/lan/README.md)。本地打包与解压启动不代表双机验证完成。
