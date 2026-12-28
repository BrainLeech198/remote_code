"""Dynamic LAN routing. A tool call always supplies an explicit session ID."""
import asyncio
import base64
import http.client
import math
import secrets
import ssl
import time

from mcp import types

from ...core import lan, mcp_sessions
from . import tools, files, tasks, screens
from ...agent.transfer import TransferError

LIST = {"remote_list_sessions": "列出本机明确接入 Codex 的未过期会话。在线状态请单独检查。",
        "remote_list_devices": "列出已接入设备的会话与证书指纹。设备重启可能更换指纹。"}
CHECK = {"remote_connection_status": "验证指定会话、权限、协议和剩余时间。",
         "remote_get_permissions": "查询被控端当前实际开放的权限。",
         "remote_connection_metrics": "查询被控端测得的流量、延迟和活动请求数。",
         "remote_reconnect": "仅重新验证同一个目标。不会重放操作或重新申请权限。",
         "remote_diagnostics": "检查已选择目标的 TLS、会话和能力。"}
ID = {"type": "string", "pattern": "^[0-9a-f]{64}$",
      "description": "从 remote_list_sessions 取得并向用户确认的目标编号，禁止自动替换。"}
HINTS = {
    "SESSION_NOT_FOUND": "请重新列出会话，并在桌面端接入目标。",
    "SESSION_EXPIRED": "请重新配对并接入 Codex。",
    "MCP_CONFIG_OUTDATED": "会话已变化或对端版本不兼容，请核对设备和版本。",
    "PERMISSION_DENIED": "请检查被控端的会话和授权状态。",
    "CONNECTION_TIMEOUT": "请检查网络和端口后重试查询。",
    "CONNECTION_RESET": "请确认对方是否停止共享。",
    "DEVICE_OFFLINE": "请确认对方共享服务仍在监听。",
    "NETWORK_UNREACHABLE": "请检查网卡和路由。",
    "TLS_ERROR": "请核对证书和设备时间。",
    "CERTIFICATE_CHANGED": "请在两端重新核对证书并配对。",
    "FILE_NOT_FOUND": "请检查路径或传输编号。",
    "TRANSFER_INTERRUPTED": "请检查目录授权和网络，核对目标状态后再继续。",
    "REMOTE_BUSY": "请等待其他传输完成。",
    "RESULT_UNKNOWN": "通信中断，执行结果未知。请查询原任务编号，禁止重放。",
    "FRAME_EXPIRED": "显示器或截图已变化，请重新截图并核对坐标。",
    "COMMAND_FAILED": "命令失败，请检查返回码与输出。",
    "COMMAND_TIMEOUT": "命令执行超时，请检查任务状态。",
    "REQUEST_CONFLICT": "该请求编号已绑定其他操作，请核对原任务。",
    "INVALID_ARGUMENT": "必须提供明确的 session_id 和符合工具定义的参数。",
}


def definitions(legacy):
    for name, description in {**LIST, **CHECK}.items():
        legacy.append(types.Tool(name=name, description=description,
                                 inputSchema={"type": "object", "properties": {}, "additionalProperties": False},
                                 annotations=types.ToolAnnotations(readOnlyHint=True)))
    screens.definitions(legacy)
    tasks.definitions(legacy)
    legacy.extend(files.definitions())
    for tool in legacy:
        if tool.name not in LIST:
            schema = tool.input_schema
            schema["properties"] = {**schema["properties"], "session_id": ID}
            schema["required"] = [*schema.get("required", []), "session_id"]
            if "maxProperties" in schema:
                schema["maxProperties"] += 1
    return legacy


def status(record):
    response = lan.request(record["ip"], record["port"], base64.b64decode(record["der"], validate=True),
                           "/lan/status", token=record["token"], timeout=4)
    if response.get("protocol") != 1:
        raise ValueError()
    # Do not reflect unknown fields from a peer into tool output.
    metrics = response["metrics"]
    values = {}
    for key in ("sent", "received", "requests", "failures", "active", "seconds", "last_s",
                "up", "down", "rtt", "mean", "p95", "jitter", "loss"):
        value = metrics[key]
        if value is not None and (type(value) not in (int, float) or not math.isfinite(value) or value < 0):
            raise ValueError()
        values[key] = value
    permissions = {key: response["permissions"].get(key) is True for key in (
        "health", "desktop", "shell", "screen", "click", "scroll", "drag", "key", "type", "exec", "file_read", "file_write", "file_manage", "shared_file", "project_read", "project_task",
        "shell_checks", "app_status", "test_window")}
    return {"online": True, "mcp_ready": True, "protocol": 1, "permissions": permissions,
            "metrics": values, "paused": response.get("paused") is True, "remaining_seconds": max(0, int(record["expires"] - time.time()))}


async def call(name, arguments, explicit_null):
    started = time.monotonic()
    request_id = secrets.token_hex(12)
    ident = None

    def result(data=None, code=None):
        error = None if code is None else {"code": code, "message": HINTS[code],
                                            "retryable": code in ("CONNECTION_TIMEOUT", "CONNECTION_RESET",
                                                                  "NETWORK_UNREACHABLE", "DEVICE_OFFLINE"),
                                            "suggestion": HINTS[code]}
        return tools._tool_result({"ok": error is None, "action": name, "session_id": ident,
                                   "request_id": request_id, "data": data, "error": error,
                                   "status": "completed" if not error else "failed",
                                   "elapsed_ms": round(1000*(time.monotonic()-started), 2),
                                   "timing": {"queue_ms": None, "execution_ms": None, "transport_ms": None}})
    if explicit_null or (arguments is not None and not isinstance(arguments, dict)):
        return result(code="INVALID_ARGUMENT")
    args = dict(arguments or {})
    if name in LIST:
        if args:
            return result(code="INVALID_ARGUMENT")
        return result(await asyncio.to_thread(mcp_sessions.catalog))
    candidate = args.pop("session_id", None)
    if not isinstance(candidate, str) or len(candidate) != 64 or not all(c in "0123456789abcdef" for c in candidate):
        return result(code="INVALID_ARGUMENT")
    ident = candidate
    try:
        ref, record = await asyncio.to_thread(mcp_sessions.resolve, ident)
        if name in screens.NAMES:
            captured = await asyncio.to_thread(screens.call, record, name, args)
            return result(captured) if name == "remote_list_displays" else captured
        if name in tasks.OPS or name in tasks.ACTIONS:
            if name in tasks.ACTIONS and "request_id" in args:
                import re
                supplied = args.pop("request_id")
                if not isinstance(supplied, str) or not re.fullmatch("[a-f0-9]{24,64}", supplied):
                    return result(code="INVALID_ARGUMENT")
                request_id = supplied
            task = await asyncio.to_thread(tasks.call, record, name, args, request_id)
            code = {"unknown": "RESULT_UNKNOWN", "failed": "COMMAND_FAILED",
                    "timeout": "COMMAND_TIMEOUT"}.get(task.get("state")) if name in tasks.ACTIONS else None
            if task.get("error_code") == "frame_expired":
                code = "FRAME_EXPIRED"
            return result(task, code)
        if name in files.OPERATIONS:
            return result(await asyncio.to_thread(files.call, ref, name, args))
        if name in CHECK:
            if args:
                return result(code="INVALID_ARGUMENT")
            return result(await asyncio.to_thread(status, record))
    except FileNotFoundError:
        return result(code="SESSION_NOT_FOUND")
    except (lan.LanRequestError, TransferError) as exc:
        return result(code={"request_conflict": "REQUEST_CONFLICT", "request_rejected": "MCP_CONFIG_OUTDATED", "not_found": "FILE_NOT_FOUND",
                            "bad_request": "INVALID_ARGUMENT", "busy": "REMOTE_BUSY",
                            "grant_changed": "PERMISSION_DENIED"}.get(exc.code, "PERMISSION_DENIED"))
    except ssl.SSLCertVerificationError:
        return result(code="CERTIFICATE_CHANGED")
    except ssl.SSLError:
        return result(code="TLS_ERROR")
    except TimeoutError:
        return result(code="CONNECTION_TIMEOUT")
    except ConnectionRefusedError:
        return result(code="DEVICE_OFFLINE")
    except (ConnectionResetError, http.client.HTTPException):
        return result(code="CONNECTION_RESET")
    except OSError:
        return result(code="NETWORK_UNREACHABLE")
    except (ValueError, TypeError, AttributeError, KeyError, OverflowError) as exc:
        return result(code="SESSION_EXPIRED" if "过期" in str(exc) else "MCP_CONFIG_OUTDATED")
    return await tools.call(ref, name, args, lan_mode=True)
