"""MCP schemas for the shared task client."""
from mcp import types
from ..task_client import OPS, ACTIONS, call

ID = {"type": "string", "pattern": "^[a-f0-9]{24,64}$"}
def definitions(legacy):
    command = next(t for t in legacy if t.name == "remote_exec")
    legacy.append(types.Tool(name="remote_exec_async", description="提交一次已授权的 PowerShell 命令并返回任务编号。",
                             inputSchema=dict(command.input_schema)))
    for tool in legacy:
        if tool.name in ACTIONS:
            tool.input_schema["properties"] = {**tool.input_schema["properties"], "request_id": ID}
    for name, op in OPS.items():
        properties = {} if op == "list" else {"task_id": ID}
        if op == "output":
            properties["offset"] = {"type": "integer", "minimum": 0, "maximum": 65536}
        legacy.append(types.Tool(name=name, description={
            "list": "列出本次会话最近的任务状态。", "status": "查询原任务，不重复提交。",
            "output": "按字符偏移读取任务输出，每页最多 4096 字符。", "cancel": "请求取消原任务。"
        }[op], inputSchema={"type": "object", "properties": properties,
                            "required": [] if op == "list" else ["task_id"], "additionalProperties": False}))
