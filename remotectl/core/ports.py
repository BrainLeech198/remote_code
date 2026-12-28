"""Port selection for local HTTP endpoints, independent of stdio MCP."""
import argparse
import errno
from http.server import ThreadingHTTPServer


class LocalServer(ThreadingHTTPServer):
    # In particular, Windows SO_REUSEADDR can allow a second listener.
    allow_reuse_address = False


def port_number(text):
    if not text.isdecimal() or len(text) > 5 or int(text) > 65535:
        raise argparse.ArgumentTypeError("端口范围为 1–65535，输入 0 自动分配")
    return int(text)


def add_port(parser, default, fallback=True):
    parser.add_argument("--port", type=port_number, default=default,
                        help=f"监听端口（默认 {default}，0 表示自动分配）")
    if fallback:
        parser.add_argument("--auto-port", action="store_true",
                            help="指定端口被占用或受限时，允许系统自动分配其他端口")


def conflict(exc):
    return exc.errno in (errno.EADDRINUSE, errno.EACCES) or getattr(exc, "winerror", None) in (10048, 10013)


def bind_local(start, port, fallback):
    try:
        return start(port)
    except OSError as exc:
        if not port or not conflict(exc) or not fallback():
            raise
    return start(0)


def failure(port, exc):
    if conflict(exc):
        return f"端口 {port} 已被占用或受限。请指定其他 --port，或使用 --port 0 自动分配。"
    return f"本机监听失败（系统错误 {exc.errno}）"
