# AI agent 接口说明

版本：schema 1.0，对应 `remotectl 0.1.0`。

本文是控制端 AI agent 的契约来源。不同 agent 只需选择一种调用通道：

- **Shell 型 agent**：调用 `python -m remotectl <动作>`，解析 stdout 的 JSON。
- **HTTP 型 agent**：调用本地 API `http://127.0.0.1:8790/api/...`，解析响应 JSON。

两条通道共享同一命令总线，动作名、参数名、返回结构一致。

## 1. 统一返回信封

所有动作与 API 都返回如下结构（`/ping` 也使用此结构）：

```json
{
  "ok": true,
  "data": {},
  "error": null,
  "error_code": null,
  "elapsed_ms": 12,
  "action": "windows",
  "platform": "windows"
}
```

失败时：

```json
{
  "ok": false,
  "data": null,
  "error": "invalid integer parameter: x",
  "error_code": "bad_request",
  "elapsed_ms": 0,
  "action": "click",
  "platform": "windows"
}
```

规则：

- 只看 `ok` 判断成功与否；不要靠 HTTP 状态码或退出码猜结果。
- `error_code` 是稳定机器码，适合 agent 做分支决策。
- `data` 的具体结构由动作决定，见第 5 节。
- CLI 退出码：`ok=true` 为 0，否则为 1。

## 2. 能力发现（建议 agent 启动时先调用）

### 2.1 本地 manifest

```powershell
python -m remotectl manifest
```

或 HTTP：

```http
GET http://127.0.0.1:8790/api/manifest
```

返回 `data` 包含：

- `schema_version`
- `actions`：每个动作的 `name`、`summary`、`params`、`returns`、`risk`、`platforms`
- `error_codes`

`risk` 取值：`none`（只读）、`low`（移动焦点/指针/输入）、`high`（任意命令）、`mixed`（批量）。

### 2.2 远程能力探测

```powershell
python -m remotectl capabilities
python -m remotectl health
```

`capabilities` 返回实际平台支持表；`health` 返回主机名、用户名和平台。建议流程：**health → capabilities → 根据 risk 决定是否调用**。

## 3. 通道 A：Shell 型 agent（CLI）

通用形式：

```powershell
python -m remotectl <动作> [参数] [--profile 会话名] [--url URL] [--token TOKEN] [--pretty]
```

连接信息优先级：

1. 命令行 `--url` + `--token`
2. 环境变量 `REMOTE_URL` + `REMOTE_TOKEN`
3. `--profile` 指定的命名会话
4. 当前激活会话

会话管理：

```powershell
python -m remotectl session set dev https://xxx.trycloudflare.com <token>
python -m remotectl session list
python -m remotectl session use dev
python -m remotectl session delete dev
```

`session list` 返回的 token 已脱敏。

## 4. 通道 B：HTTP 型 agent（本地 API）

启动：

```powershell
python -m remotectl api --port 8790
# 可选认证：
python -m remotectl api --port 8790 --api-token <本地API令牌>
```

### 端点表

| 方法 | 路径 | 请求体 | 说明 |
|---|---|---|---|
| GET | `/api/manifest` | — | 本地动作 schema |
| GET | `/api/sessions` | — | 会话列表，token 脱敏 |
| GET | `/api/health` | — | 转发远程 health |
| GET | `/api/capabilities` | — | 转发远程 capabilities |
| POST | `/api/session` | `{"name","url","token"}` | 写入并激活会话 |
| POST | `/api/action` | `{"action","args", "profile"/"url"/"token" 可选}` | 执行任意动作 |
| POST | `/api/exec` | `{"cmd","cwd"?,"timeout"?}` | 执行 shell 命令 |

所有响应都是统一信封。认证：若启动时指定了 `--api-token`，所有请求需带 `X-Token` 头。

### 4.1 被控端授权接口

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/pair/request` | 发起配对，body `{"client_id","label"}`，返回 `request_id` 与 6 位 `code` |
| GET | `/pair/status?request_id=...` | 轮询配对状态；批准后返回会话 `token` |
| GET | `/approval/status?approval_id=...` | 轮询高风险动作审批状态；批准后返回一次性 `token` |

**安全边界**：授权决定（`pair/decide`、`approval/decide`）**不提供 HTTP 端点**，只能由被控端 GUI 在进程内调用。即使持有公网 URL 与 agent token，也无法自行批准配对或高风险动作；这是防止隧道把授权机制绕过的必要限制。

授权粒度为 C 级：

1. **配对授权**：控制端 `python -m remotectl pair NAME --url URL` 会显示配对码；被控端 GUI 显示同一码，人工核对并点击允许后签发会话 token。
2. **低风险动作**：配对后自动执行。
3. **高风险动作**（`exec` / `batch`）：第一次调用返回 `approval_required` 与 `approval_id`；控制端客户端自动轮询 `/approval/status`，GUI 批准后用一次性凭据重发。对 AI agent 表现为一次普通调用。

示例：

```http
POST /api/action HTTP/1.1
Content-Type: application/json

{"action":"click","args":{"x":420,"y":360}}
```

```http
POST /api/exec HTTP/1.1
Content-Type: application/json

{"cmd":"whoami","timeout":30}
```

## 5. 动作参考

### 5.1 只读 / 无副作用

| 动作 | CLI 形式 | 参数 | `data` |
|---|---|---|---|
| `health` | `health` | — | `host`、`user`、`platform` |
| `capabilities` | `capabilities` | — | `platform`、`capabilities` |
| `manifest` | `manifest` | — | schema 全量 |
| `windows` | `windows` | — | 数组：`title`、`handle`、`x`、`y`、`width`、`height` |
| `resolution` | `resolution` | — | `width`、`height`、`x`、`y` |
| `screen` | `screen [--max-width N] [--save 路径]` | `max_width`? | `mime`、`width`、`height`、`base64`、`bytes`；CLI 加 `--save` 时改为返回 `path` 并移除 base64 |

### 5.2 低风险桌面操作（Windows）

| 动作 | CLI 形式 | 参数 | `data` |
|---|---|---|---|
| `focus` | `focus 标题关键词` | `title`：必须唯一匹配 | `title`、`focused` |
| `click` | `click X Y` | `x`、`y` | `x`、`y`、`clicks` |
| `double-click` | `double-click X Y` | `x`、`y` | `x`、`y`、`clicks` |
| `drag` | `drag X1 Y1 X2 Y2` | `x1`、`y1`、`x2`、`y2` | `from`、`to` |
| `scroll` | `scroll X Y DELTA` | `x`、`y`、`delta`（正上负下） | `x`、`y`、`delta` |
| `key` | `key F5` / `key CTRL+R` | `keys` | `sendkeys` |
| `type` | `type "要输入的文字"` | `text` | `characters`、`method` |

`key` 支持 `CTRL`、`ALT`、`SHIFT` 组合，以及 `ENTER`、`ESC`、`TAB`、`F1`–`F12` 和单字符。`type` 通过剪贴板 + Ctrl+V 实现，支持中文，并在结束时尽量恢复原剪贴板内容。

### 5.3 高风险

| 动作 | CLI 形式 | 参数 | `data` |
|---|---|---|---|
| `exec` | `exec "命令"` | `cmd`、可选 `cwd`、`timeout`（默认 300） | `cmd`、`exit`、`stdout`、`stderr`、`elapsed` |
| `batch` | `batch '[{"action":"windows"},{"action":"resolution"}]'` | `actions` 数组，最多 50 项 | `results`、`count` |

`batch` 各项结果仍是统一信封；某一项失败不会中断后续项。agent 应逐项检查 `ok`。

## 6. 给 agent 的工具定义建议

可直接导出全部工具定义，无需手写：

```powershell
python -m remotectl tools --format openai --raw
python -m remotectl tools --format schema --raw
```

`--format openai` 输出 `{"type":"function","function":{...}}` 数组；`--format schema` 输出通用 `{name, description, parameters}` 数组；去掉 `--raw` 则包一层统一信封。

以 `click` 为例，导出结果等价于：

```json
{
  "name": "remotectl_click",
  "description": "在被控 Windows 电脑的指定屏幕坐标单击",
  "parameters": {
    "type": "object",
    "properties": {
      "x": {"type": "integer", "description": "屏幕 X 像素"},
      "y": {"type": "integer", "description": "屏幕 Y 像素"}
    },
    "required": ["x", "y"]
  }
}
```

推荐 agent 决策顺序：

1. 调 `manifest` 或 `/api/manifest`，生成本次会话的工具列表。
2. 调 `health` 确认可达，必要时调 `capabilities` 排除不支持动作。
3. 根据 `risk` 决定是否需要向用户确认；`high` 建议始终确认。
4. 调用动作，只看信封中的 `ok` 与 `error_code`。
5. 对 GUI 操作，先 `windows`/`resolution` 获取坐标范围，再 `focus`，最后 `click`/`type`。

## 7. 错误码

| code | 含义 |
|---|---|
| `bad_request` | 参数或请求体不合法 |
| `unauthorized` | 缺少或错误的 token |
| `forbidden` | 认证通过但无权限（预留） |
| `not_found` | 动作或路径不存在 |
| `unsupported` | 当前平台不支持该动作 |
| `timeout` | 执行超时 |
| `remote_error` | 远端返回异常内容 |
| `internal_error` | 内部异常 |
| `no_session` | 控制端未配置会话 |
| `connection_error` | 无法连接远端 |
| `approval_required` | 高风险动作等待被控端 GUI 授权 |
| `approval_rejected` | 高风险动作被拒绝或过期 |
| `pairing_pending` | 配对请求等待被控端确认 |
| `pairing_rejected` | 配对请求被拒绝 |

## 8. 安全与限制

- 被控服务只监听 `127.0.0.1`；公网入口是临时 Cloudflare Quick Tunnel。
- URL + bootstrap token 只能用于启动配对；真正可执行的会话 token 必须由被控端 GUI 显式批准后才签发。
- `/ping` 与 `/manifest` 免 token；其他被控端点必须带 `X-Token`。
- 本地 API 默认只绑定 localhost；不要通过隧道或反向代理暴露。
- 临时隧道 URL 重启即变；agent 应把 URL 变化视为会话失效，提示用户更新。
- 截图可能漏掉 GPU 合成的 WebGL 画布；不要仅凭截图判断页面是否渲染。
- 跨平台语义差异通过 `capabilities` 与 `unsupported` 表达，agent 不应假定所有动作在所有平台存在。

## LAN 动态入口

桌面程序「接入 Codex」配置 `RemoteCode-MCP.exe --sessions`，源码入口使用 `python -m remotectl mcp --lan --sessions`。保留原 `--profile NAME` 固定入口及原参数。动态入口下所有实际目标操作都必须额外传入 `session_id`，拒绝使用无目标请求。编号绑定本机受保护的记录版本，重写同名记录后需重新确认。临时证书指纹仅标识本次共享，不能证明跨重启的永久设备身份。

| 工具 | 用途 |
| --- | --- |
| remote_list_devices、remote_list_sessions | 只列出本用户明确接入且本地未过期的会话。online 为空表示尚未验证 |
| remote_connection_status、remote_get_permissions | 对指定会话进行有证书校验的查询，返回实际权限和剩余时间 |
| remote_connection_metrics | 读取被控端应用正文流量、延迟及活动请求数，速率单位 B/s，延迟单位 ms |
| remote_reconnect、remote_diagnostics | 用原证书重新发起一次只读状态查询，不重放操作 |

状态查询要求对端支持 LAN 状态协议 1。旧端拒绝时先核对版本，固定入口可继续用 remote_health。会话列表可能包含被控端已撤销但本机尚未删除的会话，必须检查状态才能认定在线。服务端仍会逐次检查实际授权。

### 动态入口的文件工具

所有调用显式传 `session_id`，路径使用相对目录的正斜线写法。先检查 `remote_get_permissions` 中的 `file_read` 和 `file_write`。能力仅表示被控端授权。本地收发还需控制端在文件管理页面单独授权。

- `remote_list_directory(path, offset)` 分页列目录，根目录为 `.`。
- `remote_file_info(path)` 和 `remote_file_hash(path)` 返回大小、修改时间和 SHA-256。
- `remote_compare_files(path, destination)` 比较远程 path 和本地 destination。
- `remote_download_file(path, destination, overwrite)` 和 `remote_upload_file(path, destination, overwrite)` 以源端相对路径和目标端相对路径创建后台任务，默认拒绝覆盖。
- `remote_transfer_status(transfer_id)` 查询该进程内任务的状态、字节、速率和校验结果。`remote_cancel_transfer(transfer_id)` 请求在下一检查点取消。任务编号仅在当前 MCP 进程中有效，分块文件保留在磁盘上。

### 动态入口的受管任务

`remote_exec_async` 与 `remote_exec` 使用相同命令参数。动态入口的这两个工具以及 `remote_key`、`remote_type`、`remote_click` 支持可选的 `request_id`，使用 24 至 64 个小写十六进制字符。建议调用前生成并保留唯一编号。相同会话内同一编号、同一参数只提交一次，不同参数复用编号将被拒绝。未指定时 MCP 自动生成，不能用新的调用编号代替原任务查询。

- 调用 `remote_task_status(task_id)` 查看状态和返回码，`remote_list_tasks` 查看当前权限范围内的近期任务。
- `remote_task_output(task_id, offset)` 可以在执行期间读取输出，偏移按字符计算。每页最多各 4096 个字符，每路最多保留 64 KiB 原始输出。注意输出可能含敏感信息。
- `remote_cancel_task(task_id)` 请求终止受管进程。请查询最终状态。已发生的键鼠操作和外部程序行为无法回滚。
- 所有工具均需传入原 session_id。提交响应丢失时只查询原任务。结果未知时禁止自动重放。任务记录保存在被控端当前共享会话内，授权撤销或进程退出后不能再查询。每个会话最多登记 2048 个编号。旧固定入口和旧版项目任务接口没有这项去重保证。

### 0.4.0 目录、桌面与操作记录

- `remote_list_tree(path)` 递归浏览，最多 500 项。`remote_compare_directory(path,destination)` 对比远程与本地目录。`remote_download_directory` 和 `remote_upload_directory` 使用单文件复制的同名参数，可设置 compressed。`remote_download_files(paths,destination)` 可批量下载最多 100 个文件。查询 transfer_id 查看任务状态，调用查询成功不代表传输成功，请检查 data.state、error_code 和 result。
- `remote_list_displays` 返回显示器边界。`remote_screenshot` 可设置 display_id、max_width、quality。`remote_screenshot_region` 还需要 region 数组，顺序为显示器内的左、上、宽、高，按物理像素计算。点击、滚动和拖动均使用返回的 frame 和图像坐标。滚动用 remote_scroll 的 delta，拖动用 remote_drag 的 x2 和 y2。FRAME_EXPIRED 后重新截图。
- `remote_operation_history` 仅返回当前会话已认证操作的近期元数据，最多 50 条。`remote_operation_status(request_id)` 按被控端记录编号查询，受本机历史容量限制。受管任务可用提交时的 request_id 查询。普通工具外层调用编号不一定等于远端记录编号。空列表不能证明操作没有发生。
- 动态查询一般返回 ok、session_id、request_id、status、elapsed_ms、timing、data、error。未知耗时为 null。图像、旧工具保留原响应格式。证书变化或权限错误应停止并请求人工核对。状态检查通过也不代表后续操作必定成功。
