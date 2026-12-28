"""控制端 CLI 动作注册与输出。

所有动作都输出统一 JSON 信封到 stdout，退出码 0 表示 ok=true，1 表示失败。
"""

import argparse
import base64
import json
import os
import uuid

from ..core.ports import add_port
from ..core import envelope, manifest, session
from .client import RemoteClient, request_pair, wait_for_pair

ACTIONS = [
    "health", "capabilities", "windows", "resolution", "screen",
    "focus", "click", "double-click", "drag", "scroll",
    "key", "type", "exec", "batch",
]


def emit(result, pretty=False):
    print(json.dumps(result, ensure_ascii=False, indent=2 if pretty else None))
    return 0 if isinstance(result, dict) and result.get("ok") is True else 1


def _add_action_arguments(parser, action):
    definition = manifest.get(action)
    for name, spec in definition.get("params", {}).items():
        if name == "cmd":
            parser.add_argument("cmd", nargs="+", help="要执行的命令")
        elif name == "actions":
            parser.add_argument("actions", help="动作 JSON 数组，或 @文件路径")
        elif name == "keys":
            parser.add_argument("keys", help="如 F5、ENTER、CTRL+R")
        elif name == "text":
            parser.add_argument("text", help="要输入的文字")
        elif name == "title":
            parser.add_argument("title", help="唯一窗口标题关键词")
        elif name == "max_width":
            parser.add_argument("--max-width", type=int, default=None)
        else:
            kind = int if spec.get("type") == "integer" else str
            if spec.get("required", False):
                parser.add_argument(name, type=kind, help=name)
            else:
                parser.add_argument(
                    "--" + name.replace("_", "-"), dest=name,
                    type=kind, default=None, help=name)
    if action == "screen":
        parser.add_argument("--save", default=None, help="保存 JPEG 到指定路径")
        parser.add_argument("--keep-base64", action="store_true",
                            help="输出中保留 base64 数据")


def _make_action_handler(action):
    def handler(args):
        client, error = RemoteClient.from_args(args)
        if error:
            return emit(error, args.pretty)
        params = {}
        for name in manifest.get(action).get("params", {}):
            if name == "cmd":
                params["cmd"] = " ".join(args.cmd)
                continue
            value = getattr(args, name, None)
            if value is not None:
                params[name] = value
        if action == "batch":
            raw = args.actions
            if raw.startswith("@"):
                try:
                    with open(raw[1:], "r", encoding="utf-8") as handle:
                        parsed = json.load(handle)
                except Exception as exc:
                    return emit(envelope.failure("bad_request", str(exc)), args.pretty)
            else:
                try:
                    parsed = json.loads(raw)
                except ValueError as exc:
                    return emit(envelope.failure("bad_request", str(exc)), args.pretty)
            if not isinstance(parsed, list):
                return emit(envelope.failure("bad_request", "actions must be an array"),
                            args.pretty)
            params["actions"] = parsed

        result = client.call(action, params)
        if action == "screen" and result.get("ok") and args.save:
            data = result.get("data") or {}
            encoded = data.get("base64")
            if not encoded:
                return emit(envelope.failure("remote_error", "no image data in response"),
                            args.pretty)
            path = os.path.abspath(os.path.expanduser(args.save))
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            with open(path, "wb") as handle:
                handle.write(base64.b64decode(encoded))
            result["data"] = {
                key: value for key, value in data.items() if key != "base64"
            }
            result["data"]["path"] = path
            if args.keep_base64:
                result["data"]["base64"] = encoded
        return emit(result, args.pretty)
    return handler


def _pair_handler(args):
    """向被控端发起配对，等待 GUI 批准后保存会话。"""
    url = args.url or os.environ.get("REMOTE_URL")
    if not url:
        return emit(envelope.failure("bad_request", "--url or REMOTE_URL is required"),
                    args.pretty)
    client_id = args.client_id or uuid.uuid4().hex
    started = request_pair(url, client_id=client_id, label=args.label or "")
    if not started.get("ok"):
        return emit(started, args.pretty)
    info = started["data"]
    result = wait_for_pair(url, info["request_id"], timeout=args.timeout)
    if not result.get("ok"):
        return emit(result, args.pretty)
    status = (result.get("data") or {}).get("status")
    if status != "approved":
        return emit(envelope.failure(
            "pairing_rejected", "配对未被授权：%s" % status,
            data={"code": info["code"], "status": status}), args.pretty)
    token = (result.get("data") or {}).get("token")
    session.set_profile(args.name, url, token)
    return emit(envelope.success({
        "name": args.name, "code": info["code"], "status": "approved",
        "token_masked": token[:4] + "..." + token[-4:],
    }, action="pair"), args.pretty)


def _session_handler(args):
    operation = args.operation
    if operation == "set":
        result = envelope.success(session.set_profile(args.name, args.url, args.token),
                                  action="session.set")
    elif operation == "list":
        result = envelope.success(session.list_profiles(), action="session.list")
    elif operation == "use":
        ok = session.use_profile(args.name)
        result = (envelope.success({"name": args.name, "active": args.name},
                                   action="session.use")
                  if ok else envelope.failure("not_found", "unknown session: %s" % args.name))
    elif operation == "delete":
        ok = session.delete_profile(args.name)
        result = (envelope.success({"name": args.name, "deleted": True},
                                   action="session.delete")
                  if ok else envelope.failure("not_found", "unknown session: %s" % args.name))
    else:
        result = envelope.failure("bad_request", "unknown session operation")
    return emit(result, args.pretty)


def _manifest_handler(args):
    return emit(envelope.success(manifest.build(), action="manifest"), args.pretty)


def _tools_handler(args):
    """从 manifest 生成 AI agent 可直接使用的工具定义。"""
    tools = []
    for name, definition in sorted(manifest.ACTIONS.items()):
        properties = {}
        required = []
        for param, spec in definition.get("params", {}).items():
            prop = {"type": spec.get("type", "string")}
            if spec.get("description"):
                prop["description"] = spec["description"]
            if prop["type"] == "array":
                prop["items"] = {"type": "object"}
            properties[param] = prop
            if spec.get("required"):
                required.append(param)
        parameters = {"type": "object", "properties": properties}
        if required:
            parameters["required"] = required
        function_name = "remotectl_" + name.replace("-", "_")
        if args.format == "openai":
            tools.append({
                "type": "function",
                "function": {
                    "name": function_name,
                    "description": definition["summary"],
                    "parameters": parameters,
                },
            })
        else:
            tools.append({
                "name": function_name,
                "description": definition["summary"],
                "parameters": parameters,
            })
    if args.raw:
        print(json.dumps(tools, ensure_ascii=False, indent=2 if args.pretty else None))
        return 0
    return emit(envelope.success(
        {"format": args.format, "count": len(tools), "tools": tools},
        action="tools"), args.pretty)


def _api_handler(args):
    from ..controller.api import run_api
    return run_api(args)


class _McpProfile(argparse.Action):
    def __call__(self, parser, namespace, value, option_string=None):
        if getattr(namespace, self.dest) is not None:
            parser.error("--profile must be specified exactly once")
        if not value.strip():
            parser.error("--profile must not be blank")
        setattr(namespace, self.dest, value)


def _mcp_handler(args):
    import sys

    try:
        from .mcp_server.server import run_mcp
    except ModuleNotFoundError as error:
        if error.name != "mcp":
            raise
        executable = sys.executable.replace("'", "''")
        print(f"Install MCP with this Python: & '{executable}' -m pip install "
              "-r requirements-mcp.txt", file=sys.stderr)
        return 1

    try:
        if getattr(args, "sessions", False):
            run_mcp(None, True)
        elif getattr(args, "lan", False):
            run_mcp(args.profile, True)
        else:
            run_mcp(args.profile)
    except KeyboardInterrupt:
        pass
    return 0


def register_controller(subparsers, common):
    mcp_parser = subparsers.add_parser(
        "mcp", allow_abbrev=False, help="Start the controller MCP server over stdio")
    target = mcp_parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--sessions", action="store_true", help="Use explicitly enrolled LAN sessions")
    target.add_argument("--profile", action=_McpProfile,
                            help="Fixed profile name")
    mcp_parser.add_argument("--lan", action="store_true", help="Use an explicit temporary LAN session")
    mcp_parser.set_defaults(func=_mcp_handler)

    def report_mcp_error(message):
        # argparse can include the supplied value in malformed option errors.
        safe_messages = {
            "--profile must be specified exactly once",
            "--profile must not be blank",
            "unrecognized arguments for mcp",
        }
        if message not in safe_messages:
            message = "invalid mcp arguments; use mcp --help for usage"
        argparse.ArgumentParser.error(mcp_parser, message)

    mcp_parser.error = report_mcp_error
    parse_mcp_args = mcp_parser.parse_known_args

    def parse_mcp_known_args(args=None, namespace=None):
        parsed, extras = parse_mcp_args(args, namespace)
        if extras:
            # The parent parser would otherwise echo unknown values in its error.
            mcp_parser.error("unrecognized arguments for mcp")
        return parsed, extras

    mcp_parser.parse_known_args = parse_mcp_known_args

    subparsers.add_parser("manifest", parents=[common],
                          help="输出完整动作 schema（本地，无需连接）"
                          ).set_defaults(func=_manifest_handler)

    tools_parser = subparsers.add_parser("tools", parents=[common],
                                         help="导出 AI agent function-calling 工具定义")
    tools_parser.add_argument("--format", choices=["openai", "schema"], default="openai",
                              help="输出格式：openai 工具定义或通用 JSON Schema")
    tools_parser.add_argument("--raw", action="store_true",
                              help="只输出工具数组，不包统一信封")
    tools_parser.set_defaults(func=_tools_handler)

    pair_parser = subparsers.add_parser("pair", parents=[common],
                                        help="发起配对，等待被控端 GUI 授权")
    pair_parser.add_argument("name", help="保存的会话名")
    pair_parser.add_argument("--label", default="", help="控制端显示名称")
    pair_parser.add_argument("--client-id", default=None)
    pair_parser.add_argument("--timeout", type=int, default=300)
    pair_parser.set_defaults(func=_pair_handler)

    session_parser = subparsers.add_parser("session", parents=[common],
                                           help="管理控制端会话")
    session_sub = session_parser.add_subparsers(dest="operation", required=True)
    set_parser = session_sub.add_parser("set", parents=[common])
    set_parser.add_argument("name")
    set_parser.add_argument("url")
    set_parser.add_argument("token")
    set_parser.set_defaults(func=_session_handler)
    list_parser = session_sub.add_parser("list", parents=[common])
    list_parser.set_defaults(func=_session_handler)
    use_parser = session_sub.add_parser("use", parents=[common])
    use_parser.add_argument("name")
    use_parser.set_defaults(func=_session_handler)
    delete_parser = session_sub.add_parser("delete", parents=[common])
    delete_parser.add_argument("name")
    delete_parser.set_defaults(func=_session_handler)
    session_parser.set_defaults(func=_session_handler)

    for action in ACTIONS:
        definition = manifest.get(action)
        parser = subparsers.add_parser(action, parents=[common],
                                       help=definition["summary"])
        _add_action_arguments(parser, action)
        parser.set_defaults(func=_make_action_handler(action))

    api_parser = subparsers.add_parser("api", parents=[common],
                                       help="启动本地 HTTP 控制 API（供 HTTP 型 agent 调用）")
    add_port(api_parser, 8790)
    api_parser.add_argument("--api-token", default=None,
                            help="可选：要求本地 API 请求带 X-Token")
    api_parser.set_defaults(func=_api_handler)
