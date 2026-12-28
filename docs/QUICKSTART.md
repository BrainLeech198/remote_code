# Remote Code 双端快速开始

两台 Windows x64 电脑使用同一份便携 ZIP。完整解压，保留 `RemoteCtl` 和 `RemoteCode-MCP` 两个同级目录。桌面程序负责发现、配对和本机批准，MCP 程序负责让 A 上的 AI 使用已保存的 LAN 会话。

**端口设置**  本地 Codex MCP 使用 stdio，无需监听 TCP。B 端共享默认使用 8765，可在启动前填写 1–65535，填 0 由系统分配。端口冲突时可确认自动换端口，或取消后手动修改。启动后以界面显示的实际端口为准。运行中请先停止共享再换端口。换端口后 A 需重新发现或输入新地址、重新配对并接入 Codex，旧会话不会自动迁移。本机代理也支持 `serve --port 0`，实际端口见启动日志。

1. **被控端 B** 打开 `RemoteCtl/RemoteCtl.exe`，进入「局域网」，选择两台设备可互访的网卡，勾选发现并点「启动共享」。使用手动地址时可以不开启发现。
2. **控制端 A** 进入「局域网」→「连接设备」。选择网卡并勾选发现，双击 B 或选中后按回车。也可直接点「手动地址」，输入私网 IPv4 或 `IP:端口`，默认端口为 8765。对照 B 的「共享与授权」页核对完整指纹，再点「申请控制」。
   - B 只有一条请求时会自动选中。双方核对六位码，B 选择「仅查询状态」或「连续远程操作」，点「允许配对」。连续操作还需在本机确认一次权限。请在发起后 120 秒内完成配对。若 A 在领取前关闭窗口，未领取的授权会随请求到期清除。
   - 连续操作允许对方以 B 的当前账号运行任意 PowerShell 命令、打开程序、查看主屏并操作鼠标和键盘。仅向可信人员授权，最长 1 小时。B 可随时点「停止远程操作」保留状态查询，或「停止共享」撤销整个会话。已启动的外部程序可能继续运行。
3. A 配对成功后直接点「接入 Codex」并确认，首次配置启动参数为 `--sessions`。此后再次接入只更新本机加密会话目录，已运行的动态入口可直接查询。关闭配对弹窗后，在同一「连接设备」页的「本次连接」中仍可按地址选择会话，重新接入 Codex 或断开会话。
4. A 点击「断开会话」后，B 会撤销授权并停止共享。若 A 提示无法确认撤销，请 B 在本机点击「停止共享」。再次连接时由 B 重新启动共享。

首次安装、从固定入口升级或更换程序路径后，请重新加载 MCP 或重启 Codex。调用 `remote_list_sessions` 核对地址和证书指纹。每次操作显式传入 `session_id`。选中标志仅表示最后一次接入，不能证明在线。用 `remote_connection_status` 检查在线状态和权限。断开或过期后禁止自动改用其他会话。

旧版固定入口排障时可在首页打开「使用说明 / Codex 接入」，或手动使用下面的命令并替换路径和会话名。

```powershell
codex mcp add remote-code -- 'D:\RemoteCode\RemoteCode-MCP\RemoteCode-MCP.exe' --profile 'CubeRobot-LAN'
codex mcp list
```

在 A 重新打开目标 Codex 会话，检查工具是否已加载。客户端需要知道**程序路径和会话名**。B 无需安装 Codex 或 Python。参考 [Codex MCP 配置说明](https://developers.openai.com/codex/mcp)。

## 让 Codex 开始工作

可在 A 的新对话中输入「请用 Remote Code MCP 调用 remote_list_sessions，核对设备后指定 session_id 调用 remote_health 确认目标，再打开记事本并截图确认。只在新建的空白窗口输入测试文字，保持文档不保存。」

| MCP 工具 | 用法 |
|---|---|
| `remote_exec` | 运行 PowerShell。打开程序可用 `Start-Process notepad.exe`。可传 `cwd` 和 `timeout_seconds`，检查退出码、标准输出、错误输出和超时状态。 |
| `remote_screenshot` | 查看主屏，返回 JPEG、尺寸和当前 `frame`。 |
| `remote_click` | 传最新的 `frame` 和截图内的 `x`、`y`，无需自行换算屏幕缩放。 |
| `remote_type` | 向当前焦点输入中英文，保留原剪贴板。 |
| `remote_key` | 发送 `ENTER`、`BACKSPACE`、方向键或 `CTRL+A` 等组合键。 |

请保持 B 桌面解锁，输入前核对前台窗口，避免双方同时操作。系统安全桌面和更高权限的窗口可能无法控制。机器人电机、机械归位和固件烧录仍需现场确认。

## 项目只读开发协助

B 完成配对后，进入「开发工具」，点击「开启开发只读协助」，选择项目目录，确认协助方、读取权限和会话有效期。可选登记应用的本地健康接口。A 在 Codex 中可连续使用 `remote_project_info`、`remote_project_list`、`remote_project_read`、`remote_project_app_status`、`remote_project_shell_check` 和 `remote_project_audit`。固定 shell 检查查询版本，B 可暂停、恢复或结束协助。

此功能需要包含项目只读工具的新版本。请先用不含敏感信息的测试项目验证两端连接和授权；真实一体机上的项目目录、日志及现场体验仍需验收。

## 连续远程操作

B 在待批准列表里核对 A 显示的六位码，再选择“允许连续远程操作”。这次会话最多持续 1 小时；B 可随时点“停止远程操作”，也可用“停止共享”一并撤销配对。默认“允许（仅查询）”不会开放桌面控制工具。

授权后 A 的 LAN MCP 提供：

- `remote_exec`：执行 PowerShell 命令，返回 stdout、stderr、退出码、超时和截断状态。可以用 `Start-Process` 启动程序。
- `remote_screenshot`：查看一体机主屏图像，并返回 frame 和图像尺寸。
- `remote_click`：用最近截图的 frame 及图像坐标点击。
- `remote_type`、`remote_key`：向当前前台窗口输入文字或发送按键。

命令以 B 当前 Windows 账号权限执行。通用 shell 无法可靠阻止脚本触发硬件；归位、转电机、烧录固件仍需在一体机现场确认，不要通过 `remote_exec` 触发这些流程。

## 一次授权开发只读协助

B 完成配对后点「开启开发只读协助」，选择要协助的项目目录，按需填写应用显示名和一体机本地健康端口，核对协助方、项目、范围和会话剩余时间后确认。A 在任意已加载 Remote Code MCP 的 Codex 项目对话里可连续调用项目只读工具。B 随时能暂停、恢复或结束本次项目协助。

remote_project_info 显示项目和授权状态。remote_project_list 分页列出目录。remote_project_read 返回 UTF-8 文本尾部，每次最多 32 KiB。remote_project_app_status 只查询授权时填写的 127.0.0.1 端口上的固定 GET /api/health。remote_project_audit 查看最近操作记录。默认隐藏 Git、常见虚拟环境、凭据目录、密钥文件和 .env。该模式不能修改文件、执行命令或操作硬件。

便携验收包见 dist/DEV-01/R01/RemoteCode-DEV-01-R01.zip。旧版安装包和测试包保留在原位置。

## 粘贴给新 AI 对话

> 请使用已加载的 Remote Code MCP。先调用 remote_health 确认连接。若我要执行项目任务，先调用 remote_project_task 获取 B 已登记的任务名称，再用 remote_run_project_task 运行该名称。返回实际输出、退出码和是否截断。若工具尚未加载，请提示我配置控制端 EXE 与已配对会话名。若 B 未授权，请告诉我需要在 B 点击哪个按钮。

B 要执行项目任务时点击「登记项目任务」，选择目录、任务名称、CMD 或 PowerShell，并核对完整命令后确认。一次登记一个任务。B 可撤销任务或停止共享。工作目录用于解析相对路径，命令仍以 B 的当前 Windows 用户权限运行。超时或撤销时，任务派生的进程可能继续运行。

测试点击时由 B 先开启专用测试窗。A 先用 `remote_test_screenshot`，取返回的 frame 和图内坐标交给 `remote_test_click`，再截图确认计数。关闭窗口可撤销这类操作。

## 本机端口冲突

本机 Codex MCP 走标准输入输出，不需要额外开放 HTTP 端口。在被控端「共享与授权」上方或本机代理界面修改端口，运行中先停止服务。端口冲突时选择自动分配，或取消后手动填写。控制端的手动地址要填写被控端实际显示的端口。

源码启动的独立本机 HTTP 服务支持以下方式。默认只绑定回环地址，只有指定 `--auto-port` 才会在固定端口不可用时自动改用空闲端口。端口 0 直接交由系统分配。请根据启动输出更新 HTTP 客户端地址。

```powershell
python -m remotectl api --port 8790 --auto-port
python -m remotectl serve --port 0
```

仅使用 LAN MCP 时无需启动上述两个 HTTP 服务。
