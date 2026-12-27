# Remote Code 双端快速开始

同一份 `Remote-Code-Setup.exe` 可以在 A 和 B 安装。安装后从开始菜单打开「Remote Code」，首页有「使用说明 / Codex 接入」。使用便携 ZIP 时请完整解压，保留程序旁边的依赖目录。桌面程序负责发现、配对和本机批准，MCP 程序负责让 A 上的 AI 使用已保存的 LAN 会话。

1. B 打开 `RemoteCtl/RemoteCtl.exe`，进「局域网」，选 WLAN，开启发现并启动共享。
2. A 打开同一桌面程序，在附近设备列表请求连接。找不到时可用「手动地址」。首次现场核对完整证书指纹。B 核对请求和六位码后选择权限：默认仅查询；需要四项远程操作时选择「允许连续远程操作」。记下 A 界面保存的会话名。
3. A 配对成功后直接点「接入 Codex」并确认，软件使用刚配对的会话更新 Codex 配置。桌面快捷方式为「Remote Code」。排障时也可在首页打开「使用说明 / Codex 接入」，或手动使用下面的命令并替换路径和会话名。

```powershell
codex mcp add remote-code -- 'D:\RemoteCode\RemoteCode-MCP\RemoteCode-MCP.exe' --profile 'CubeRobot-LAN'
codex mcp list
```

在 A 重新打开目标 Codex 会话，检查工具是否已加载。客户端需要知道**程序路径和会话名**。B 无需安装 Codex 或 Python。参考 [Codex MCP 配置说明](https://developers.openai.com/codex/mcp)。

## 项目只读开发协助

B 完成配对后，点击「开启开发只读协助」，选择项目目录，确认协助方、读取权限和会话有效期。可选登记应用的本地健康接口。A 在 Codex 中可连续使用 `remote_project_info`、`remote_project_list`、`remote_project_read`、`remote_project_app_status`、`remote_project_shell_check` 和 `remote_project_audit`。固定 shell 检查查询版本，B 可暂停、恢复或结束协助。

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
