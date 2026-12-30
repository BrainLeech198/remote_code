"""Local LAN audit. Never serialize arbitrary request or response objects."""
from collections import OrderedDict
import re
import secrets
import threading
import time

SENSITIVE = re.compile(
    r"(?i)pass(?:word|wd|phrase)?|pwd|secret|token|credential|api[-_ ]?key|"
    r"authorization|bearer|cookie|private[-_ ]?key|access[-_ ]?key|"
    r"密码|密钥|口令|令牌|://[^/\s]+@|\b(?:sk|ghp|github_pat|AKIA)[-_a-zA-Z0-9]{8,}")
BLOB = re.compile(r"[A-Za-z0-9+/_=-]{64,}")
ACTIONS = {"capture": "屏幕截图", "displays": "显示器查询", "scroll": "鼠标滚轮", "drag": "鼠标拖动",
           "exec": "执行命令", "type": "文本输入", "key": "快捷键", "screen": "屏幕截图",
           "click": "鼠标点击", "read": "文件读取", "list": "目录浏览", "info": "项目状态",
           "audit": "项目审计", "app_status": "应用状态", "shell_check": "Shell 检查"}
ROUTES = {"/lan/live/video": "实时屏幕", "/lan/live/input": "实时键鼠",
          "/lan/live/quality": "切换画质",
          "/lan/operations": "查询操作记录", "/lan/status": "会话状态", "/lan/heartbeat": "连接心跳", "/lan/pair": "权限申请", "/lan/claim": "领取会话", "/lan/revoke": "断开会话",
          "/lan/health": "健康检查", "/lan/app-status": "应用状态", "/lan/shell-check": "Shell 检查",
          "/lan/project-task": "项目任务", "/lan/test-window": "测试窗口"}
RISK = {"执行命令", "项目任务", "文本输入", "快捷键", "鼠标点击", "修改建议", "文件修改", "权限变更", "文件重命名", "文件删除", "新建目录"}


def clean(value, limit=512):
    if not isinstance(value, str):
        return ""
    if SENSITIVE.search(value):
        return "〔敏感信息已隐藏〕"
    return BLOB.sub("〔长编码已折叠〕", value)[:limit].encode("utf8", "replace").decode()


def describe(path, data):
    kind = ROUTES.get(path, "其他请求")
    if path in ("/lan/remote-control", "/lan/project-read", "/lan/test-window"):
        action = data.get("action")
        if isinstance(action, str):
            kind = ACTIONS.get(action, kind)
    if path == "/lan/tasks":
        kind = {"submit": "任务提交", "status": "任务查询", "output": "任务输出",
                "cancel": "操作取消", "list": "任务列表"}.get(data.get("op"), "任务请求")
    if path == "/lan/transfer":
        kind = {"info": "文件校验", "list": "目录浏览", "read": "文件下载",
                "resume": "传输准备", "append": "文件上传", "commit": "文件修改",
                "rename": "文件重命名", "delete": "文件删除", "mkdir": "新建目录"}.get(data.get("action"), "文件请求")
    if path == "/lan/file":
        kind = "修改建议" if data else "文件读取"
    detail = ""
    if kind == "文件重命名":
        detail = clean(data.get("new_name"))
    elif kind == "文本输入" and isinstance(data.get("text"), str):
        detail = f"{len(data['text'])} 个字符"
    elif kind == "执行命令":
        detail = clean(data.get("command"), 32768)
    elif kind in ("鼠标点击", "鼠标拖动", "鼠标滚轮"):
        detail = str(tuple(data.get(k) for k in ("x", "y", "x2", "y2", "delta") if type(data.get(k)) is int))
    elif kind == "快捷键":
        keys = data.get("keys")
        if isinstance(keys, str) and re.fullmatch(
                r"(?i)(?:(?:ctrl|alt|shift|win)\+)+(?:[a-z0-9]|F[1-9][0-2]?)|ENTER|ESC|TAB|SPACE", keys):
            detail = keys
    elif kind == "项目任务":
        detail = clean(data.get("name"))
    return dict(kind=kind, detail=detail,
                path=clean(data.get("path")) if path in ("/lan/project-read", "/lan/transfer") else "",
                cwd=clean(data.get("cwd")) if kind == "执行命令" else "")


class Journal:
    def __init__(self, capacity=2000):
        self.lock = threading.Lock()
        self.rows = OrderedDict()
        self.capacity = capacity
        self.revision = 0
        self.evicted = 0

    def snapshot(self):
        with self.lock:
            return [dict(row) for row in reversed(self.rows.values())]

    def operations(self, session, request_id):
        # Only the current session's authenticated remote requests are visible.
        # Local approvals, other sessions, file names and command bodies stay local.
        keys = ("id", "request_id", "kind", "state", "received", "elapsed_ms", "queue_ms")
        result = []
        with self.lock:
            for row in reversed(self.rows.values()):
                if not session or row["session"] != session or not row.get("authenticated"):
                    continue
                if row["kind"] == "查询操作记录":
                    continue
                if request_id and request_id != row["request_id"]:
                    continue
                result.append({key: row[key] for key in keys})
                if len(result) == 50:
                    break
        return result

    def begin(self, pairing, source, kind="远程请求"):
        ident = secrets.token_hex(12)
        row = dict(id=ident, request_id=ident, session=pairing.audit_session,
                   device=clean(pairing.partner_name), source=source, kind=kind,
                   received=time.time(), state="已接收", detail="", path="", cwd="",
                   started=None, finished=None, elapsed_ms=None, queue_ms=None,
                   retry=None, cancelled=False, history=["已接收"])
        with self.lock:
            self.rows[ident] = row
            if len(self.rows) > self.capacity:
                self.rows.popitem(last=False)
                self.evicted += 1
            self.revision += 1
        return ident

    def change(self, ident, state, **fields):
        with self.lock:
            row = self.rows.get(ident)
            if row is None:
                return
            row.update(fields, state=state, history=row["history"] + [state])
            if state == "正在执行":
                row["started"] = time.time()
                row["queue_ms"] = round(1000 * (row["started"] - row["received"]), 2)
            self.revision += 1

    def finish(self, ident, status, result, sent, received, unknown=False):
        code = result.get("exit_code")
        state = result.get("state")
        if unknown:
            verdict = "结果未知"
        elif result.get("timed_out") or state == "timeout":
            verdict = "超时"
        elif status == 403 and result.get("error_code") not in (
                "execution_failed", "capture_failed", "action_failed", "not_found"):
            verdict = "已拒绝"
        elif status != 200 or code or state in ("failed", "error", "busy", "unavailable") or result.get("ok") is False:
            verdict = "失败"
        elif state == "rejected":
            verdict = "已拒绝"
        else:
            verdict = "成功"
        now = time.time()
        with self.lock:
            row = self.rows.get(ident)
            if not row:
                return
            elapsed = round(1000 * (now - row["started"]), 2) if row["started"] else None
        self.change(ident, verdict, finished=now, elapsed_ms=elapsed, sent=sent, received_bytes=received,
                    exit_code=code, error=clean(result.get("error_code")),
                    stdout_chars=len(result.get("stdout") or ""), stderr_chars=len(result.get("stderr") or ""))
