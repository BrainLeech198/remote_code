"""The single read-only controller tool exposed by this unit."""

import json
import time

from mcp import types
from mcp.shared.exceptions import MCPError

from . import connection, results

HEALTH_TOOL = "remote_health"


def health_tool():
    return types.Tool(
        name=HEALTH_TOOL,
        description="认证查询固定命名会话的健康状态，返回服务自报的主机、用户和平台。",
        inputSchema={"type": "object", "properties": {}, "additionalProperties": False},
        annotations=types.ToolAnnotations(readOnlyHint=True),
    )


def _tool_result(value):
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(value, ensure_ascii=False))],
        structuredContent=value, isError=not value["ok"],
    )


async def call(profile, name, arguments, *, explicit_null=False, lan_mode=False):
    if name != HEALTH_TOOL:
        raise MCPError(-32602, "Unknown tool")
    if explicit_null or (arguments is not None and
                         (not isinstance(arguments, dict) or arguments)):
        return _tool_result(results.result(None, 0, code="bad_request"))
    started = time.monotonic()
    try:
        if lan_mode:
            data, code, target = await connection.query_health(profile, lan_mode=True)
        else:
            data, code, target = await connection.query_health(profile)
    except Exception:
        data, code, target = None, "internal_error", None
    elapsed_ms = int((time.monotonic() - started) * 1000)
    return _tool_result(results.result(target, elapsed_ms, data, code))
