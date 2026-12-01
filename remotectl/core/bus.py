"""统一命令总线。

被控端 /exec、控制端 CLI、本地 API 都调用这里的 dispatch，
保证同一动作在任何入口下的参数校验、错误码和返回结构完全一致。
"""

import getpass
import os
import socket
import time

from . import envelope, manifest
from ..platforms import PlatformError, get_provider

MAX_BATCH = 50


def _require(args, key, kind):
    value = args.get(key)
    if kind == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise PlatformError("bad_request", "invalid integer parameter: %s" % key)
        return value
    if kind == "str":
        if not isinstance(value, str) or not value.strip():
            raise PlatformError("bad_request", "invalid string parameter: %s" % key)
        return value
    raise PlatformError("bad_request", "invalid parameter: %s" % key)


def _ints(args, *keys):
    return [_require(args, key, "int") for key in keys]


def dispatch(action, args=None, provider=None, started_ms=None):
    """执行一个动作，返回统一信封。"""
    started = started_ms if started_ms is not None else int(time.time() * 1000)
    args = args or {}
    if not isinstance(args, dict):
        return envelope.failure("bad_request", "args must be an object",
                                action=action, started_ms=started)
    if action not in manifest.ACTIONS:
        return envelope.failure("not_found", "unknown action: %s" % action,
                                action=action, started_ms=started)

    provider = provider or get_provider()
    try:
        data = _execute(action, args, provider)
    except PlatformError as exc:
        return envelope.failure(exc.code, exc.message, action=action,
                                platform=provider.platform, started_ms=started)
    except Exception as exc:  # noqa: BLE001 - 边界层必须把异常转成 JSON
        return envelope.failure("internal_error", str(exc), action=action,
                                platform=provider.platform, started_ms=started)
    return envelope.success(data, action=action, platform=provider.platform,
                            started_ms=started)


def _execute(action, args, provider):
    if action == "health":
        return {
            "ok": True,
            "host": os.environ.get("COMPUTERNAME") or socket.gethostname(),
            "user": os.environ.get("USERNAME") or getpass.getuser(),
            "platform": provider.platform,
        }
    if action == "capabilities":
        return {"platform": provider.platform, "capabilities": provider.capabilities()}
    if action == "manifest":
        return manifest.build(provider.platform)
    if action == "exec":
        cmd = _require(args, "cmd", "str")
        cwd = args.get("cwd")
        timeout = int(args.get("timeout", 300))
        return provider.exec_command(cmd, cwd=cwd, timeout=timeout)
    if action == "batch":
        actions = args.get("actions")
        if not isinstance(actions, list) or not actions:
            raise PlatformError("bad_request", "actions must be a non-empty array")
        if len(actions) > MAX_BATCH:
            raise PlatformError("bad_request", "batch limit is %d" % MAX_BATCH)
        results = []
        for item in actions:
            if not isinstance(item, dict) or "action" not in item:
                results.append(envelope.failure("bad_request", "invalid batch item"))
                continue
            results.append(dispatch(item["action"], item.get("args") or {},
                                    provider=provider))
        return {"results": results, "count": len(results)}
    if action == "windows":
        return provider.list_windows()
    if action == "resolution":
        return provider.resolution()
    if action == "screen":
        return provider.screen(max_width=args.get("max_width"))
    if action == "focus":
        return provider.focus(_require(args, "title", "str"))
    if action == "click":
        x, y = _ints(args, "x", "y")
        return provider.click(x, y, count=1)
    if action == "double-click":
        x, y = _ints(args, "x", "y")
        return provider.click(x, y, count=2)
    if action == "drag":
        x1, y1, x2, y2 = _ints(args, "x1", "y1", "x2", "y2")
        return provider.drag(x1, y1, x2, y2)
    if action == "scroll":
        x, y, delta = _ints(args, "x", "y", "delta")
        return provider.scroll(x, y, delta)
    if action == "key":
        return provider.key(_require(args, "keys", "str"))
    if action == "type":
        return provider.type_text(_require(args, "text", "str"))
    raise PlatformError("not_found", "unknown action: %s" % action)
