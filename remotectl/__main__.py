"""remotectl CLI 入口。"""

import argparse
import sys

from . import __version__
from .agent.serve import run_serve


def build_parser():
    parser = argparse.ArgumentParser(
        prog="remotectl",
        description="双角色远程命令协助工具：被控端 serve / 控制端动作与本地 API",
    )
    parser.add_argument("--version", action="version", version="remotectl " + __version__)
    subparsers = parser.add_subparsers(dest="command")

    serve_parser = subparsers.add_parser("serve", help="以被控端身份启动本机命令服务")
    serve_parser.add_argument("--port", type=int, default=8765)
    serve_parser.add_argument("--token", help="指定 token；省略时使用用户目录中的 token")
    serve_parser.add_argument("--tunnel", action="store_true", help="同时启动 Cloudflare 临时隧道")
    serve_parser.set_defaults(func=run_serve)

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
