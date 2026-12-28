"""Side-effect requests submit once. A transport failure permits only status queries."""
import base64
import http.client
import re
import time

from ..core import lan

OPS = {"remote_task_status": "status", "remote_task_output": "output",
       "remote_cancel_task": "cancel", "remote_list_tasks": "list"}
ACTIONS = {"remote_exec": "exec", "remote_exec_async": "exec", "remote_key": "key",
           "remote_type": "type", "remote_click": "click", "remote_scroll": "scroll", "remote_drag": "drag"}


def call(record, name, args, request_id):
    def send(**data):
        result = lan.request(record["ip"], record["port"], base64.b64decode(record["der"], validate=True),
                             "/lan/tasks", data, record["token"], timeout=8, source_ip=record.get("source_ip"))
        if not isinstance(result, dict) or record["token"] in str(result):
            raise ValueError()
        return result

    if name in OPS:
        if not set(args) <= ({"task_id", "offset"} if OPS[name] == "output" else {"task_id"}):
            raise ValueError()
        return send(op=OPS[name], **args)
    if not isinstance(request_id, str) or not re.fullmatch("[a-f0-9]{24,64}", request_id):
        raise ValueError()
    action = ACTIONS[name]
    if "action" in args:
        raise ValueError()
    try:
        try:
            result = send(op="submit", task_id=request_id, payload={**args, "action": action})
        except (OSError, http.client.HTTPException):
            result = send(op="status", task_id=request_id)
        if name == "remote_exec_async":
            return result
        end = time.monotonic() + 310
        while result.get("state") in ("queued", "running"):
            if time.monotonic() >= end:
                return {"task_id": request_id, "state": "unknown"}
            time.sleep(.25)
            result = send(op="status", task_id=request_id)
        if action == "exec" and result.get("state") in ("completed", "timeout", "failed"):
            result.update(stdout="", stderr="", command=args.get("command"), cwd=args.get("cwd"),
                          timed_out=result["state"] == "timeout",
                          elapsed_seconds=(result.get("execution_ms") or 0)/1000)
            offset = 0
            while offset is not None:
                page = send(op="output", task_id=request_id, offset=offset)
                for key in ("stdout", "stderr"):
                    result[key] += page[key]
                previous = offset
                offset = page["next_offset"]
                if offset is not None and (type(offset) is not int or offset != previous+4096 or offset > 65536):
                    raise ValueError()
        return result
    except lan.LanRequestError as exc:
        if exc.code != "not_found":
            raise
    except (OSError, http.client.HTTPException):
        pass
    return {"task_id": request_id, "state": "unknown"}
