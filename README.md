# Remote Code

[Windows 版本下载](https://github.com/BrainLeech198/remote_code/releases) · [Qt 快速开始](docs/QUICKSTART.md) · [0.6.0 测试范围](docs/TEST-0.6.0.md)

面向 AI 编程助手的远程项目协作与应用维护工具。产品名从本轮起使用 **Remote Code**。现有试用包、窗口和 Python 入口仍使用旧标识 `RemoteCtl.exe`、`remotectl`，便于复现历史版本。见[开发路线](docs/ROADMAP.md)。

Windows 双端包包含桌面端与独立的 MCP EXE。连接和 Codex 配置见[双端快速开始](docs/QUICKSTART.md)。

## 当前能力与边界

Windows 桌面端通过局域网配对，控制端通过 MCP 使用临时会话。B 端默认只授权状态查询；经六位码核对后，可单独授权本次会话连续执行命令、截屏、点击和键盘输入，并可随时停止。单文件分享与修改建议仍需 B 主动分享和逐次审阅。旧版 Cloudflare 命令服务另见下文。

## 启动局域网桌面

开发验证环境为 Windows x64、Python 3.13。在项目根目录用 PowerShell 执行

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-lan.txt -r requirements-mcp.txt
.\.venv\Scripts\python.exe -m remotectl desktop
```

仅在双方同意的隔离测试环境使用。两端选择局域网和可互访的私网接口，按需启用共享与发现。A 右键 B 请求连接，也可手动填地址。双方核对完整指纹和配对码，B 确认方向与权限后批准。A 在「MCP 接入」接入所选会话。源码运行动态入口的命令如下。

```powershell
.\.venv\Scripts\python.exe -m remotectl mcp --sessions --lan
```

关闭发现仍可能保留监听。结束时在 B 停止共享，若提示未确认则重试，确认旧会话无法再次查询。详细说明见[开发与验收](docs/development.md)。

A 调用 remote_list_sessions 核对目标，并显式传入 session_id。B 端按动作授权后，A 才能在授权范围内调用 `remote_exec`、`remote_screenshot`、`remote_click`、`remote_type` 和 `remote_key`。命令以 B 当前 Windows 用户权限运行，单次最长 300 秒并返回输出、错误和退出码；启动后台程序请用 PowerShell `Start-Process`。B 可点“停止远程操作”保留配对状态，或点“停止共享”撤销整个会话。截屏返回图像和 frame，点击必须引用这张图的 frame 与图像坐标。

`remote_exec` 是当前 Windows 账号权限下的通用 PowerShell 执行入口，无法从任意命令中可靠识别并隔离会触发硬件的脚本。不要用远程命令执行归位、转电机或烧录；这些操作仍须由你在一体机现场确认。

## 安装包与版本

[v0.5.1 预发布版](https://github.com/BrainLeech198/remote_code/releases/tag/v0.5.1) 包含 Windows x64 安装包与便携包，两者都附带 MCP，不附带 Codex。详见[更新日志](CHANGELOG.md)和[测试及已知问题](docs/TEST-0.5.1.md)。参见[版本与发布约定](docs/release-versioning.md)。

## 原有跨网络模式

一个程序，两种角色：

- **被控端**：在远程 Windows 电脑上运行，启动本机命令服务与 Cloudflare 临时隧道；对方不需要安装依赖、不需要配置环境。
- **控制端**：在本机 AI agent 侧运行，通过会话配置或环境变量连接远程电脑，执行动作并返回统一 JSON。

设计取舍：核心只用 Python 标准库；接口层平台无关、Windows provider 优先；所有入口共用同一命令总线和返回信封。详见 [AI agent 接口文档](docs/AI_AGENT_INTERFACE.md)。

## 1. 环境要求

- 控制端与被控端均需 Python 3.8+。
- 被控端首次使用 `--tunnel` 时会从 GitHub 下载 `cloudflared.exe` 到 `~/.remotectl/bin/`，不会写入项目仓库。
- 凭据保存在用户目录 `~/.remotectl/`，不进入 git：
  - `sessions.json`：控制端命名会话
  - `token.txt`：被控端 token

## 2. 被控端：在远程电脑上启动

```powershell
cd D:\File\idea\ai\remote_code
python -m remotectl serve --tunnel
```

终端会打印：

```text
AGENT_URL=https://<随机>.trycloudflare.com
AGENT_TOKEN=<随机 token>
```

把这两行**安全地**传给控制端。按 `Ctrl+C` 停止服务与隧道。

只在本机调试、不需要隧道时：

```powershell
python -m remotectl serve --port 8765
```

带 Tkinter 的 Python 可改用图形界面（启动/停止、URL 与 token 一键复制、活动日志）：

```powershell
py -3.13 -m remotectl gui --tunnel
```

若 `python` 缺少 Tkinter，可用 `py -3.13` 或 python.org 安装包；核心 CLI 不依赖 Tkinter。

**授权模型**：被控端不会仅凭 URL + token 放行。控制端先发起配对，被控端 GUI 显示 6 位配对码，人工核对后点击允许，才签发会话 token。之后低风险动作（只读、鼠标键盘）自动执行；高风险动作 `exec` / `batch` 每次都需在被控端 GUI 点“允许执行”。

## 3. 控制端：连接并操作

推荐走配对授权（被控端 GUI 会显示配对码并要求点击允许）：

```powershell
python -m remotectl pair dev --url https://<随机>.trycloudflare.com --label "我的控制端"
python -m remotectl health
python -m remotectl windows
python -m remotectl resolution
python -m remotectl click 420 360
python -m remotectl type "魔方练习"
python -m remotectl exec "whoami"
```

也可以直接给环境变量，不落盘：

```powershell
$env:REMOTE_URL = "https://<随机>.trycloudflare.com"
$env:REMOTE_TOKEN = "<token>"
python -m remotectl health
```

两侧 GUI：

```powershell
py -3.13 -m remotectl gui --role agent --tunnel   # 被控端：授权、日志、URL/token
py -3.13 -m remotectl control-gui                 # 控制端：配对、会话、动作、结果
```

查看动作清单（本地，无需连接）：

```powershell
python -m remotectl manifest --pretty
python -m remotectl tools --format openai --raw
```

`tools` 会直接从 manifest 生成 AI agent 可加载的 function-calling 工具定义。

截图并保存到控制端：

```powershell
python -m remotectl screen --save "$env:USERPROFILE\Pictures\remote-screen.jpg"
```

批量动作：

```powershell
python -m remotectl batch "[{\"action\":\"windows\"},{\"action\":\"resolution\"}]"
```

所有动作输出到 stdout 的都是统一 JSON 信封；`ok=true` 时退出码 0，否则为 1。

## 4. 给 HTTP 型 AI agent 的本地 API

如果 agent 不能执行 shell、只能发 HTTP 请求，可在控制端启动本地 API：

```powershell
python -m remotectl api --port 8790
```

可用端点：

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/api/manifest` | 获取动作 schema，agent 可自发现能力 |
| GET | `/api/health` | 检查远程连通性 |
| GET | `/api/capabilities` | 获取远程平台能力表 |
| GET | `/api/sessions` | 列出会话名（token 已脱敏） |
| POST | `/api/session` | 写入命名会话 |
| POST | `/api/action` | 执行任意动作 |
| POST | `/api/exec` | 执行 shell 命令的快捷端点 |

示例：

```powershell
curl http://127.0.0.1:8790/api/manifest
curl -X POST http://127.0.0.1:8790/api/action -H "Content-Type: application/json" -d "{\"action\":\"click\",\"args\":{\"x\":420,\"y\":360}}"
```

本地 API 只监听 `127.0.0.1`。可用 `--api-token <值>` 要求请求带 `X-Token`；不要把它暴露到公网。

## 5. 安全边界

- `/ping` 与 `/manifest` 不需要 token；其余被控端端点都需要 `X-Token`。
- 拿到 `AGENT_URL` + `AGENT_TOKEN` 的人可在被控电脑上执行该账户权限内的命令。只把凭据交给可信对象，不要放进聊天记录或截图。
- `exec` 属于高风险动作；`batch` 的风险取决于其中各项动作。
- Cloudflare Quick Tunnel 是临时地址，无 SLA；重启后 URL 变化。
- 若凭据泄露：被控端删除 `~/.remotectl/token.txt` 后重启 `serve`，控制端重新执行 `session set`。
- 配对与高风险审批的决定只在被控端 GUI 进程内完成，HTTP/隧道不提供 `/pair/decide` 或 `/approval/decide`；持有 URL + token 也无法自行放行。
- 本工具不是长期生产隧道方案；成熟后可替换为 named tunnel，而上层动作接口不变。

## 6. 验证状态

2026-12-01 在 Windows 11 实机完成一次公网 Quick Tunnel 端到端验证：

- 公网 `/ping` 返回主机名与用户名。
- 控制端 `pair` 发起配对，被控端 GUI 核对 6 位码并点击允许，签发会话 token。
- 经隧道执行 `health`、`screen`（2560×1440 JPEG）、`windows` 均成功。
- 经隧道发起 `exec` 高风险动作，被控端 GUI 逐条允许后返回 `exit=0` 与 `tunnel-ok`。
- 从公网直接 `POST /pair/decide` 返回 404 `authorization decisions are local-only`，确认无法绕过 GUI 自我授权。

尚未覆盖：真实跨机（非本机自连）、长时间隧道稳定性、键鼠动作在实体桌面上的效果、打包分发。

## 7. 目录结构

```text
remotectl/
  core/          动作清单、返回信封、会话存储、命令总线
  platforms/     平台抽象；win32.py 为 Windows 实现
  agent/         被控端服务、隧道管理、serve 入口
  controller/    远程客户端、CLI、本地 HTTP API
docs/
  AI_AGENT_INTERFACE.md
tests/
```

## 8. 后续扩展

新增 Linux/macOS 时只需增加 `platforms/<os>.py` 并在 `platforms/__init__.py` 中注册；动作名、JSON 契约和 AI agent 调用方式保持不变。不支持的动作通过 `capabilities` 与 `unsupported` 错误码表达。

待办需求（含「运行全部批准」危险授权模式的设计约束、打包、跨机验证等）见 [`docs/ROADMAP.md`](docs/ROADMAP.md)。
