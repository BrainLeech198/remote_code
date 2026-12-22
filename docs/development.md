# 开发与验收

从 [README](../README.md) 建立环境。控制端由 AI 客户端启动 stdio 子进程。被控端不需要安装 AI 客户端。开发时分别核对以下路径。

| 入口 | 代码 | 重点 |
|---|---|---|
| 首页与局域网 | `remotectl/lan_app.py`、`core/lan_discovery.py`（后者相对 remotectl） | 发现只提供候选地址，显示名不能证明身份 |
| 配对 | `remotectl/controller/lan.py`、`remotectl/core/lan.py`、`remotectl/agent/lan.py` | 现场核对、限时授权、服务端撤销 |
| MCP | `remotectl/controller/cli.py`、`remotectl/controller/mcp_server/` | 显式会话、工具清单、结果与错误 |
| 原有服务 | `remotectl/agent/server.py`、`remotectl/core/bus.py` | 单独审查跨网络权限，勿将原有命令集视为 LAN 权限 |

## 本地验证

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -p "test*.py"
```

使用虚构数据和回环测试。提交变更时记录基线提交号、环境、命令、退出码、通过和跳过数、未测项与回退方式。涉及权限的变更需独立复测。请勿在公开问题中粘贴真实会话、设备信息或密钥。

## 双机验收计划

经双方授权后，在独立测试网络用同版程序验证。先拒绝一次，再核对并允许。验证查询仅返回预期状态，关闭发现后区分手动监听与停止共享。分别测试停止、返回首页和关窗，确认旧授权失效、监听释放。重新共享后旧授权仍须失效。发现不可用时手动地址应走相同的身份核对流程。记录两端观察到的状态，任一端无法确认停止就暂停试用。

## 打包

使用新的空输出目录，在独立的 Python 3.13 x64 构建环境安装 `requirements-lan-build.txt`，执行 `python -m PyInstaller --workpath build/desktop --distpath dist/desktop packaging/lan/RemoteCtl-Desktop.spec`。保留整个 RemoteCtl 目录。旧版仅被控端构建见 [Agent 说明](../packaging/lan/README.md)。本地打包与解压启动不代表双机验证完成。
