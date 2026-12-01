"""统一 JSON 返回信封与错误码。

所有控制端命令、被控端 /exec、本地 API 都返回同一结构，AI agent 只需解析一套格式：

    {
      "ok": true/false,
      "data": ...,
      "error": null 或错误描述,
      "error_code": null 或稳定错误码,
      "elapsed_ms": 整数,
      "action": 动作名（可选）,
      "platform": 平台名（可选）
    }
"""

import time


ERROR_CODES = {
    "bad_request": "请求或参数不合法",
    "unauthorized": "缺少或错误的认证凭据",
    "forbidden": "认证通过但无权限",
    "not_found": "动作或资源不存在",
    "unsupported": "当前平台不支持该动作",
    "timeout": "执行超时",
    "remote_error": "远端返回错误",
    "internal_error": "内部异常",
    "no_session": "未配置控制会话",
    "connection_error": "无法连接远端",
    "approval_required": "高风险动作需要被控端授权",
    "approval_rejected": "高风险动作被被控端拒绝",
    "pairing_pending": "配对请求等待被控端确认",
    "pairing_rejected": "配对请求被被控端拒绝",
}


def _now_ms():
    return int(time.time() * 1000)


def success(data=None, action=None, platform=None, started_ms=None, **extra):
    """构造成功信封。"""
    result = {
        "ok": True,
        "data": data,
        "error": None,
        "error_code": None,
        "elapsed_ms": _now_ms() - started_ms if started_ms is not None else 0,
    }
    if action:
        result["action"] = action
    if platform:
        result["platform"] = platform
    result.update(extra)
    return result


def failure(code, message=None, data=None, action=None, platform=None,
            started_ms=None, **extra):
    """构造失败信封。code 应为 ERROR_CODES 中的稳定错误码。"""
    if code not in ERROR_CODES:
        code = "internal_error"
    result = {
        "ok": False,
        "data": data,
        "error": message or ERROR_CODES[code],
        "error_code": code,
        "elapsed_ms": _now_ms() - started_ms if started_ms is not None else 0,
    }
    if action:
        result["action"] = action
    if platform:
        result["platform"] = platform
    result.update(extra)
    return result


def is_success(result):
    """兼容地判断一个结果是否为成功信封。"""
    return isinstance(result, dict) and result.get("ok") is True
