"""Validate remote health envelopes and construct safe MCP result data."""

_MESSAGES = {
    "bad_request": "工具参数不合法。",
    "no_session": "未找到指定的命名会话。",
    "session_config_error": "命名会话配置无效或无法读取。",
    "unauthorized": "远端拒绝了认证凭据。",
    "forbidden": "远端拒绝了访问权限。",
    "connection_error": "无法连接到指定会话的服务。",
    "timeout": "健康查询等待超时。",
    "remote_error": "远端健康响应无效或查询失败。",
    "internal_error": "健康查询发生本地错误。",
}


def health_data(response, *, sensitive=()):
    """Return only validated self-reported fields, or a safe error code."""
    if not isinstance(response, dict) or response.get("action") != "health":
        return None, "remote_error"
    if response.get("ok") is False:
        code = response.get("error_code")
        return None, code if code in ("unauthorized", "forbidden") else "remote_error"
    data = response.get("data")
    if response.get("ok") is not True or not isinstance(data, dict) or data.get("ok") is not True:
        return None, "remote_error"
    if response.get("error") is not None or response.get("error_code") is not None:
        return None, "remote_error"
    fields = ("host", "user", "platform")
    if any(not isinstance(data.get(key), str) or not data[key].strip() for key in fields):
        return None, "remote_error"
    if "platform" in response and response["platform"] != data["platform"]:
        return None, "remote_error"
    if any(secret and secret in data[key] for secret in sensitive for key in fields):
        return None, "remote_error"
    return {key: data[key] for key in fields}, None


def result(target, elapsed_ms, data=None, code=None):
    if code is not None and code not in _MESSAGES:
        code = "internal_error"
    return {
        "ok": code is None,
        "target": target,
        "action": "health",
        "data": data if code is None else None,
        "elapsed_ms": max(0, int(elapsed_ms)),
        "error_code": code,
        "error": _MESSAGES.get(code),
    }
