"""remotectl CLI 入口。

用法：
  python -m remotectl serve --tunnel           # 被控端
  python -m remotectl session set dev URL TOKEN
  python -m remotectl health                   # 控制端动作
  python -m remotectl api --port 8790          # 本地 HTTP 控制 API
"""

import argparse
import sys

from . import __version__
from .agent.serve import run_serve
from .controller.cli import register_controller


def _run_gui(args):
    # 延迟导入：没有 Tkinter 的 Python 仍可使用其余 CLI 功能。
    role = getattr(args, "role", "agent")
    if role == "controller":
        from .controller.gui import run_controller_gui
        return run_controller_gui(args)
    from .agent.gui import run_gui
    return run_gui(args)


def _run_controller_gui(args):
    args.role = "controller"
    return _run_gui(args)


def build_parser():
    parser = argparse.ArgumentParser(
        prog="remotectl",
        description="双角色远程命令协助工具：被控端 serve / 控制端动作与本地 API",
    )
    parser.add_argument("--version", action="version", version="remotectl " + __version__)
    subparsers = parser.add_subparsers(dest="command")

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--profile", default=None, help="会话名")
    common.add_argument("--url", default=None, help="直接指定被控端 URL")
    common.add_argument("--token", default=None, help="直接指定 token")
    common.add_argument("--pretty", action="store_true", help="缩进输出 JSON")

    serve_parser = subparsers.add_parser("serve", help="以被控端身份启动本机命令服务")
    serve_parser.add_argument("--port", type=int, default=8765)
    serve_parser.add_argument("--token", help="指定 token；省略时使用用户目录中的 token")
    serve_parser.add_argument("--tunnel", action="store_true", help="同时启动 Cloudflare 临时隧道")
    serve_parser.set_defaults(func=run_serve)

    gui_parser = subparsers.add_parser("gui", help="启动图形界面（被控端或控制端）")
    gui_parser.add_argument("--role", choices=["agent", "controller"], default="agent",
                            help="界面角色：agent=被控端，controller=控制端")
    gui_parser.add_argument("--port", type=int, default=8765)
    gui_parser.add_argument("--token", help="指定 token；省略时使用用户目录中的 token")
    gui_parser.add_argument("--tunnel", action="store_true", help="被控端同时启动 Cloudflare 隧道")
    gui_parser.set_defaults(func=_run_gui)

    control_gui_parser = subparsers.add_parser("control-gui", help="启动控制端图形界面")
    control_gui_parser.set_defaults(func=_run_controller_gui)

    register_controller(subparsers, common)
    lan_agent = subparsers.add_parser("lan-agent", help="临时局域网被控端")
    lan_agent.set_defaults(func=lambda args: __import__(
        "remotectl.agent.lan", fromlist=["run_gui"]).run_gui())
    lan_controller = subparsers.add_parser("lan-controller", help="临时局域网控制端")
    lan_controller.set_defaults(func=lambda args: __import__(
        "remotectl.controller.lan", fromlist=["run_gui"]).run_gui())
    app = subparsers.add_parser("desktop", help="打开统一桌面首页")
    app.set_defaults(func=lambda args: __import__(
        "remotectl.lan_app", fromlist=["run_gui"]).run_gui())
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not hasattr(args, "func"):
        parser.print_help()
        return 2
    return args.func(args) or 0


if __name__ == "__main__":
    sys.exit(main())
