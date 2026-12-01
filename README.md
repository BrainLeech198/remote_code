# remotectl — 双角色远程命令协助工具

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

## 3. 控制端：连接并操作

推荐用命名会话保存连接信息：

```powershell
python -m remotectl session set dev https://<随机>.trycloudflare.com <token>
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
- 本工具不是长期生产隧道方案；成熟后可替换为 named tunnel，而上层动作接口不变。

## 6. 目录结构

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

## 7. 后续扩展

新增 Linux/macOS 时只需增加 `platforms/<os>.py` 并在 `platforms/__init__.py` 中注册；动作名、JSON 契约和 AI agent 调用方式保持不变。不支持的动作通过 `capabilities` 与 `unsupported` 错误码表达。
