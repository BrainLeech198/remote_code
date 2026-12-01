"""remotectl - 双角色远程命令协助工具。

一个应用同时支持两种角色：
  - serve: 被控端，启动本机命令服务与可选临时隧道
  - 控制端 CLI / 本地 API: 通过结构化动作操作远程电脑

设计原则：
  - 核心只依赖 Python 标准库
  - 接口层平台无关，平台实现放在 platforms/
  - 所有输出统一使用 envelope.JSON 信封，便于 AI agent 解析
"""

__version__ = "0.1.0"
