"""控制端 CLI 动作注册与输出。

所有动作都输出统一 JSON 信封到 stdout，退出码 0 表示 ok=true，1 表示失败。
"""

import argparse
import base64
import json
import os
import time

from ..core import envelope, manifest, session
from .client import RemoteClient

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
            parser.add_argument(name, type=int, help=name)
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


def register_controller(subparsers, common):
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
    api_parser.add_argument("--port", type=int, default=8790)
    api_parser.add_argument("--api-token", default=None,
                            help="可选：要求本地 API 请求带 X-Token")
    api_parser.set_defaults(func=_api_handler)
