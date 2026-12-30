"""Explicitly bound, temporary LAN health service. No general action dispatcher."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import hmac
import json
import secrets
import socket
import threading
import time

from ..core import lan
from ..core.metrics import Metrics
from .app_status import probe
from .command_check import CHECKS, run_check
from .project_readonly import ProjectReadError, ProjectReadOnly
from . import remote_control, audit, transfer, tasks, live
from concurrent.futures import Future, TimeoutError


CONTROL_ACTIONS = frozenset({"exec", "screen", "click", "type", "key", "scroll", "drag"})
DURATIONS = {"15 分钟": 900, "30 分钟": 1800, "1 小时": 3600, "4 小时": 14400,
             "直到停止共享": None}


class Pairing:
    def __init__(self):
        self.lock = threading.RLock()
        self.live = None
        self.live_input = threading.Lock()
        self.journal = audit.Journal()
        self.audit_session = ""
        self.metrics = Metrics()
        self.pending = {}
        self.folder = None
        self.shared_file = None
        self.diagnostic_app = None
        self.shell_checks = None
        self.project_task = None
        self.project_access = None
        self.project_access_history = []
        self.partner_name = None
        self.shell_slot = threading.Lock()
        self.test_window = None
        self.window_request = None
        self.paused = False
        self.actions = frozenset()
        self.remote_control = False
        self.screen_frame = None
        self.active_commands = set()
        self.jobs = {}
        self.control_slot = threading.Lock()
        self.probe_slot = threading.Lock()
        self.token = None
        self.expires = 0
        self.claim_deadline = None
        self.active = True
        self.attempts = []

    def active_tasks(self):
        with self.lock:
            return sum(job.finished is None for job in self.jobs.values())

    def event(self, kind, detail, state="成功", path=""):
        ident = self.journal.begin(self, "本机", kind)
        self.journal.change(ident, state, detail=audit.clean(detail), path=audit.clean(path),
                            finished=time.time())

    def _prune(self):
        now = time.time()
        self.pending = {k: v for k, v in self.pending.items() if v["expires"] > now}
        self.attempts = [t for t in self.attempts if now - t < 60]

    def _expire_session(self):
        now = time.time()
        if self.token and (now >= self.expires or
                           (self.claim_deadline is not None and now >= self.claim_deadline)):
            self.event("授权过期", "会话已结束")
            self.stop_remote_control()
            self.share_folder(None)
            if self.project_access is not None:
                self.project_access._record("end", ".", "expired")
                self.project_access_history = self.project_access.audit()
                self.project_access.close()
            self.project_access = None
            self.token = None
            self.expires = 0
            self.claim_deadline = None
            self.paused = False
            self.partner_name = None
            self.shared_file = None
            self.diagnostic_app = None
            self.shell_checks = None
            self.project_task = None
            self.test_window = None
            self.screen_frame = None
            self.pending.clear()
            return True
        return False

    def begin(self, display_name=None):
        with self.lock:
            self._expire_session()
            self._prune()
            if not self.active or self.token or len(self.pending) >= 4 or len(self.attempts) >= 12:
                raise ValueError("申请受限")
            self.attempts.append(time.time())
            ident, secret = secrets.token_hex(16), secrets.token_urlsafe(32)
            code = f"{secrets.randbelow(1000000):06d}"
            self.pending[ident] = {"hash": hashlib.sha256(secret.encode()).digest(),
                                   "code": code, "expires": time.time() + 120, "state": "pending",
                                   "display_name": display_name}
            return {"id": ident, "secret": secret, "code": code}

    def decide(self, ident, code, allow, remote_control=False, *, actions=None, duration=3600):
        with self.lock:
            self._expire_session()
            self._prune()
            item = self.pending.get(ident)
            if not self.active or self.token or not item or item["state"] != "pending":
                raise ValueError("申请已失效")
            if not hmac.compare_digest(item["code"], code):
                raise ValueError("核对码错误")
            if type(remote_control) is not bool or (remote_control and not allow):
                raise ValueError("远程操作授权无效")
            if duration not in DURATIONS.values():
                raise ValueError("授权时长无效")
            allowed = CONTROL_ACTIONS if actions is None else frozenset(actions)
            if not allowed <= CONTROL_ACTIONS or (remote_control and not allowed):
                raise ValueError("权限范围无效")
            item["state"] = "approved" if allow else "rejected"
            if allow:
                self.jobs = {}
                self.metrics = Metrics()
                self.audit_session = secrets.token_hex(8)
                self.partner_name = item.get("display_name") or "未提供名称"
                self.token = secrets.token_urlsafe(32)
                self.paused = False
                self.actions = allowed if remote_control else frozenset()
                # Finite JSON timestamp for the lifetime of this in-memory share.
                self.expires = time.time() + duration if duration else 253402300799
                # An approval abandoned by the controller must not reserve the
                # device beyond the original pairing request's lifetime.
                self.claim_deadline = item["expires"]
                self.remote_control = remote_control
                for key, other in self.pending.items():
                    if key != ident:
                        other["state"] = "rejected"

            scope = ", ".join(sorted(self.actions)) or "仅状态"
            lifetime = f"{duration} 秒" if duration else "直到停止共享"
            self.event("权限变更", f"{scope} · {lifetime}" if allow else "拒绝配对",
                       "成功" if allow else "已拒绝")

    def claim(self, ident, secret):
        with self.lock:
            self._expire_session()
            self._prune()
            item = self.pending.get(ident)
            if not self.active or not item or not hmac.compare_digest(
                    item["hash"], hashlib.sha256(secret.encode()).digest()):
                raise ValueError("申请无效")
            state = item["state"]
            if state == "approved":
                self.claim_deadline = None
                del self.pending[ident]
                return {"state": state, "token": self.token, "expires": self.expires,
                        "remote_control": self.remote_control}
            if state == "rejected":
                del self.pending[ident]
            return {"state": state}

    def authorized(self, token):
        with self.lock:
            self._expire_session()
            return bool(self.active and self.token and time.time() < self.expires
                        and hmac.compare_digest(self.token, token or ""))

    def permits(self, token, action):
        with self.lock:
            return (self.authorized(token) and not self.paused and self.remote_control
                    and isinstance(action, str) and action in self.actions)

    def share_folder(self, folder):
        with self.lock:
            if folder and (not self.authorized(self.token) or self.claim_deadline):
                raise ValueError("请先完成配对")
            if self.folder:
                self.folder.retire()
                self.event("权限变更", "撤销文件目录授权")
            self.folder = folder
            if folder:
                self.event("权限变更", "文件读写" if folder.writable else "文件只读",
                           path=str(folder.project.root))

    def set_paused(self, paused):
        with self.lock:
            if not self.authorized(self.token) or self.claim_deadline is not None:
                raise ValueError("没有有效会话")
            self.paused = paused
            if paused:
                self.live = None
            self.screen_frame = None
            self.event("权限变更", "暂停新操作" if paused else "恢复原有权限")

    def cancel_commands(self):
        with self.lock:
            tasks.cancel_all(self)
            count = 0
            for process in tuple(self.active_commands):
                try:
                    if process.poll() is None:
                        process.terminate()
                        count += 1
                except OSError:
                    self.event("操作取消", "未能停止受管进程", "失败")
            if count:
                self.event("操作取消", f"已向 {count} 个受管进程请求终止")
            return count

    def revoke(self):
        with self.lock:
            if self.active:
                self.event("断开会话", "撤销全部授权")
            self.active = False
            self.stop_remote_control()
            self.share_folder(None)
            if self.project_access is not None:
                self.project_access._record("end", ".", "session_revoked")
                self.project_access_history = self.project_access.audit()
                self.project_access.close()
            self.shared_file = None
            self.diagnostic_app = None
            self.shell_checks = None
            self.project_task = None
            self.project_access = None
            self.partner_name = None
            self.test_window = None
            self.token = None
            self.expires = 0
            self.claim_deadline = None
            self.pending.clear()

    def restrict_to_view(self, token):
        """Narrow this exact session; resuming cannot restore removed capabilities."""
        with self.lock:
            if not self.authorized(token) or self.claim_deadline or "screen" not in self.actions:
                raise ValueError("会话已变化")
            self.actions = frozenset({"screen"})
            self.screen_frame = None
            self.share_folder(None)
            self.cancel_commands()
            self.event("权限变更", "仅保留屏幕观看，已请求停止受管任务")

    def stop_remote_control(self):
        """Revoke desktop tools immediately while keeping the health session alive."""
        with self.lock:
            if self.remote_control:
                self.event("权限变更", "停止远程操作")
            self.remote_control = False
            self.screen_frame = None
            self.actions = frozenset()
            self.live = None
            self.cancel_commands()

    def visible(self):
        with self.lock:
            self._expire_session()
            self._prune()
            return [(k, v["code"]) for k, v in self.pending.items() if v["state"] == "pending"]

    def details(self):
        with self.lock:
            self._expire_session()
            self._prune()
            return [(k, v["code"], v.get("display_name") or "未提供名称")
                    for k, v in self.pending.items() if v["state"] == "pending"]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        pairing = self.server.pairing
        journal = pairing.journal
        ticket = journal.begin(pairing, self.client_address[0])
        self.received_bytes = 0
        self.metrics = None
        self.sent = 0
        self.failed = True
        try:
            self.dispatch(pairing, journal, ticket)
        except Exception:
            journal.finish(ticket, 500, {}, 0, self.received_bytes, unknown=True)
            raise
        finally:
            if self.metrics:
                self.metrics.leave(self.sent, self.received_bytes, self.failed)

    def dispatch(self, pairing, journal, ticket):
        project_grant = None
        project_status_request = False
        project_event_count = 0
        try:
            size = int(self.headers.get("Content-Length", "0"))
            limit = (262144 if self.path == "/lan/file" else
                     (4096 if self.path == "/lan/project-read" else
                      (131072 if self.path == "/lan/remote-control" else 2048)))
            if self.path == "/lan/tasks":
                limit = 131072
            if self.path == "/lan/transfer":
                limit = transfer.CHUNK + 8192
            if not 0 < size <= limit or self.headers.get("Transfer-Encoding"):
                raise ValueError()
            body = self.rfile.read(size)
            self.received_bytes = len(body)
            block = b""
            if self.path == "/lan/transfer":
                if len(body) != size:
                    raise ValueError()
                body, sep, block = body.partition(b"\n")
                if not sep or len(body) > 8191 or len(block) > transfer.CHUNK+1:
                    raise ValueError()
            data = json.loads(body)
            if not isinstance(data, dict):
                raise ValueError()
            details = audit.describe(self.path, data)
            journal.change(ticket, "权限检查", kind=details["kind"])
            # Keep route-specific expiry and denial responses. Only accept
            # descriptive metadata from the authenticated session.
            with pairing.lock:
                supplied = self.headers.get("X-LAN-Session", "")
                if (pairing.token and time.time() < pairing.expires and supplied.isascii()
                        and hmac.compare_digest(pairing.token, supplied)):
                    details.update(authenticated=True, session=pairing.audit_session)
                    self.metrics = pairing.metrics
                    self.metrics.enter()
                    if self.path == "/lan/file" and pairing.shared_file:
                        details["path"] = audit.clean(str(pairing.shared_file.path))
                    if self.path == "/lan/project-task" and data and pairing.project_task:
                        details.update(detail=audit.clean(pairing.project_task.command, 8192),
                                       cwd=audit.clean(str(pairing.project_task.directory)))
                else:
                    details = {"kind": details["kind"]}
                if pairing.paused and self.path not in (
                        "/lan/health", "/lan/status", "/lan/heartbeat", "/lan/revoke",
                        "/lan/pair", "/lan/claim"):
                    raise remote_control.RemoteControlError("paused")
            journal.change(ticket, "等待执行", **details)
            journal.change(ticket, "正在执行")
            if self.path in ("/lan/live/video", "/lan/live/input"):
                if not pairing.permits(supplied, "screen"):
                    raise remote_control.RemoteControlError("unauthorized")
                return live.serve(self, pairing, supplied, data, ticket)
            if self.path == "/lan/live/quality":
                result = live.configure(pairing, supplied, data)
            elif self.path == "/lan/pair" and (not data or set(data) == {"display_name"}):
                name = data.get("display_name")
                if name is not None and (not isinstance(name, str) or not 1 <= len(name) <= 64
                                         or not name.isprintable()):
                    raise ValueError()
                result = pairing.begin(name)
            elif self.path == "/lan/claim" and set(data) == {"id", "secret"}:
                result = pairing.claim(data["id"], data["secret"])
            elif self.path == "/lan/tasks":
                token = self.headers.get("X-LAN-Session")
                result = tasks.dispatch(pairing, token, data, self.client_address[0])
                with pairing.lock:
                    if not pairing.authorized(token) or pairing.paused:
                        raise remote_control.RemoteControlError("unauthorized")
            elif self.path == "/lan/transfer":
                token = self.headers.get("X-LAN-Session")
                folder = pairing.folder

                def guard():
                    with pairing.lock:
                        if not folder or not pairing.authorized(token) or pairing.folder is not folder:
                            raise transfer.TransferError("unauthorized")
                        if pairing.paused:
                            raise transfer.TransferError("paused")

                result = transfer.dispatch(folder, data, block, guard)
                guard()
            elif self.path == "/lan/file":
                with pairing.lock:
                    if not pairing.authorized(self.headers.get("X-LAN-Session")) or not pairing.shared_file:
                        raise ValueError()
                    result = pairing.shared_file.request(data)
            elif self.path == "/lan/test-window":
                token = self.headers.get("X-LAN-Session")
                with pairing.lock:
                    if (not pairing.authorized(token) or pairing.test_window is None
                            or pairing.window_request is not None):
                        raise ValueError()
                    future = Future()
                    job = (token, pairing.test_window, data, future)
                    pairing.window_request = job
                try:
                    result = future.result(timeout=3)
                finally:
                    with pairing.lock:
                        if pairing.window_request is job:
                            pairing.window_request = None
                        future.cancel()
            elif self.path == "/lan/remote-control":
                token = self.headers.get("X-LAN-Session")
                if not pairing.control_slot.acquire(blocking=False):
                    raise remote_control.RemoteControlError("busy")
                try:
                    with pairing.lock:
                        if not pairing.authorized(token) or not pairing.remote_control:
                            raise remote_control.RemoteControlError("unauthorized")
                    result = remote_control.execute(pairing, token, data)
                    with pairing.lock:
                        if not pairing.authorized(token) or not pairing.remote_control:
                            raise remote_control.RemoteControlError("unauthorized")
                finally:
                    pairing.control_slot.release()
            elif self.path == "/lan/project-task":
                token = self.headers.get("X-LAN-Session")
                with pairing.lock:
                    task = pairing.project_task
                    if task is None or not pairing.authorized(token):
                        raise ValueError()
                    if not data:
                        result = {"name": task.name, "shell": task.shell}
                    elif set(data) != {"name"} or data["name"] != task.name:
                        raise ValueError()
                if data:
                    if pairing.shell_slot.acquire(blocking=False):
                        try:
                            result = task.run()
                        finally:
                            pairing.shell_slot.release()
                    else:
                        result = {"state": "busy"}
                    with pairing.lock:
                        if pairing.project_task is not task or not pairing.authorized(token):
                            raise ValueError()
            elif self.path == "/lan/project-read":
                token = self.headers.get("X-LAN-Session")
                with pairing.lock:
                    project_grant = pairing.project_access
                    if project_grant is None:
                        raise ProjectReadError("unauthorized")
                    expired = bool(pairing.token and time.time() >= pairing.expires)
                    if not pairing.authorized(token):
                        raise ProjectReadError("expired" if expired else "unauthorized")
                    project_event_count = len(project_grant.events)
                    if set(data) == {"action"} and data["action"] == "info":
                        project_status_request = True
                        result = project_grant.info()
                        result["partner"] = pairing.partner_name or "paired device"
                        result["expires_at"] = time.strftime(
                            "%Y-%m-%dT%H:%M:%SZ", time.gmtime(pairing.expires)
                        )
                    elif set(data) == {"action", "path", "offset", "limit"} and data["action"] == "list":
                        result = project_grant.list(data["path"], data["offset"], data["limit"])
                    elif set(data) == {"action", "path", "tail_bytes"} and data["action"] == "read":
                        result = project_grant.read(data["path"], data["tail_bytes"])
                    elif set(data) == {"action"} and data["action"] == "audit":
                        project_status_request = True
                        result = {"events": project_grant.audit()}
                    elif set(data) == {"action"} and data["action"] == "app_status":
                        result = project_grant.app_status()
                    elif set(data) == {"action", "shell"} and data["action"] == "shell_check":
                        shell = data["shell"]
                        if not isinstance(shell, str) or shell not in CHECKS:
                            raise ProjectReadError("invalid_path")
                        if project_grant.paused:
                            raise ProjectReadError("paused")
                        result = run_check(shell)
                        project_grant._record("shell_check", shell, result["state"])
                    else:
                        raise ValueError()
            elif self.path == "/lan/shell-check" and set(data) == {"shell"}:
                shell = data["shell"]
                if not isinstance(shell, str) or shell not in CHECKS:
                    raise ValueError()
                token = self.headers.get("X-LAN-Session")
                with pairing.lock:
                    grant = pairing.shell_checks
                    if grant is None or not pairing.authorized(token):
                        raise ValueError()
                if pairing.shell_slot.acquire(blocking=False):
                    try:
                        result = run_check(shell)
                    finally:
                        pairing.shell_slot.release()
                else:
                    result = {"state": "busy"}
                with pairing.lock:
                    if pairing.shell_checks is not grant or not pairing.authorized(token):
                        raise ValueError()
            elif self.path == "/lan/app-status" and not data:
                token = self.headers.get("X-LAN-Session")
                with pairing.lock:
                    if not pairing.authorized(token) or pairing.diagnostic_app is None:
                        raise ValueError()
                    app = pairing.diagnostic_app
                if pairing.probe_slot.acquire(blocking=False):
                    try:
                        state = probe(app[1])
                    finally:
                        pairing.probe_slot.release()
                else:
                    state = "busy"
                with pairing.lock:
                    if not pairing.authorized(token) or pairing.diagnostic_app is not app:
                        raise ValueError()
                    result = {"name": app[0], "state": state}
            elif self.path == "/lan/operations" and set(data) <= {"request_id"}:
                with pairing.lock:
                    if not pairing.authorized(self.headers.get("X-LAN-Session")) or pairing.paused:
                        raise remote_control.RemoteControlError("unauthorized")
                    query = data.get("request_id")
                    if data and (not isinstance(query, str) or not 24 <= len(query) <= 64):
                        raise ValueError()
                    result = {"events": journal.operations(pairing.audit_session, query)}
            elif self.path == "/lan/status" and not data:
                with pairing.lock:
                    if not pairing.authorized(self.headers.get("X-LAN-Session")) or not self.metrics:
                        raise remote_control.RemoteControlError("unauthorized")
                    metrics = self.metrics.snapshot()
                    metrics["active_tasks"] = pairing.active_tasks()
                    metrics["active"] -= 1
                    metrics.pop("peer")
                    result = {"protocol": 1, "metrics": metrics, "paused": pairing.paused, "permissions": {
                        "health": True, "desktop": bool(pairing.actions & {"click", "key", "type", "scroll", "drag"}),
                        "shell": "exec" in pairing.actions, **{a: a in pairing.actions for a in CONTROL_ACTIONS},
                        "file_manage": bool(pairing.folder and pairing.folder.manage),
                        "file_read": pairing.folder is not None,
                        "file_write": bool(pairing.folder and pairing.folder.writable),
                        "shared_file": pairing.shared_file is not None,
                        "project_read": pairing.project_access is not None and not pairing.project_access.paused,
                        "project_task": pairing.project_task is not None, "shell_checks": pairing.shell_checks is not None,
                        "app_status": pairing.diagnostic_app is not None, "test_window": pairing.test_window is not None}}
                    if pairing.paused:
                        result["permissions"] = {k: k == "health" for k in result["permissions"]}
            elif self.path == "/lan/heartbeat" and set(data) == {"previous_ms"}:
                previous = data["previous_ms"]
                if previous is not None and (type(previous) not in (int, float) or not 0 <= previous <= 60000):
                    raise ValueError()
                with pairing.lock:
                    if not pairing.authorized(self.headers.get("X-LAN-Session")) or not self.metrics:
                        raise ValueError()
                    if previous is not None or self.metrics.peer:
                        self.metrics.beat(previous, self.client_address[0])
                    else:
                        self.metrics.peer = self.client_address[0]
                    info = self.metrics.snapshot()
                    info["active_tasks"] = pairing.active_tasks()
                    info["active"] -= 1
                    result = {"protocol": 1, "metrics": info, "control": pairing.remote_control and not pairing.paused,
                              "paused": pairing.paused,
                              "session": pairing.audit_session, "expires": pairing.expires}
            elif self.path == "/lan/health" and not data:
                with pairing.lock:
                    if not pairing.authorized(self.headers.get("X-LAN-Session")):
                        raise ValueError()
                    import platform
                    import getpass
                    result = {"ok": True, "action": "health", "data": {
                        "ok": True, "host": platform.node(), "user": getpass.getuser(),
                        "platform": platform.system().lower()}}
            elif self.path == "/lan/revoke" and not data:
                with pairing.lock:
                    if not pairing.authorized(self.headers.get("X-LAN-Session")):
                        raise ValueError()
                    pairing.revoke()
                    result = {"ok": True}
            else:
                raise ValueError()
            status = 200
        except (ValueError, TypeError, KeyError, OSError, RecursionError, TimeoutError) as exc:
            if project_grant is not None:
                action = data.get("action", "unknown")
                target = data.get("path", ".")
                # ProjectReadOnly records its own failures. Count malformed or
                # pre-dispatch failures here only if dispatch added no event.
                if len(project_grant.events) == project_event_count:
                    project_grant._record(
                        action if isinstance(action, str) and len(action) <= 20 else "unknown",
                        target if isinstance(target, str) and len(target) <= 512 else ".",
                        "denied",
                    )
            code = getattr(exc, "code", None)
            if code is None:
                message = str(exc)
                aliases = {"path_outside_project": "out_of_scope",
                           "path_excluded_or_invalid": "invalid_path",
                           "project_root_changed": "out_of_scope",
                           "file_changed": "out_of_scope",
                           "reparse_point": "out_of_scope",
                           "file_type_changed": "out_of_scope"}
                code = aliases.get(message, message)
                if isinstance(exc, OSError) and getattr(exc, "winerror", None) in (2, 3):
                    code = "not_found"
            if isinstance(exc, OSError) and (exc.errno == 28 or getattr(exc, "winerror", None) == 112):
                code = "disk_space_insufficient"
            if code not in {"request_conflict", "grant_changed", "disk_space_insufficient", "checksum_mismatch", "invalid_offset", "conflict",
                            "short_write", "cancelled", "invalid_size", "invalid_hash", "invalid_chunk", "paused", "out_of_scope", "invalid_path", "secure_open_unavailable",
                                "binary_file", "not_utf8_text", "directory_too_large", "expired",
                                "unauthorized", "not_found", "bad_request", "unsupported",
                                "execution_failed", "capture_failed", "action_failed",
                                "frame_expired", "busy"}:
                    code = "request_rejected"
            status, result = 403, {"error_code": code}
        sent = 0
        unknown = False
        try:
            if project_grant is None:
                if isinstance(result, bytes):
                    raw = result
                    result = {"ok": True}
                else:
                    raw = json.dumps(result).encode()
                if self.path == "/lan/remote-control" and len(raw) > 8 * 1024 * 1024:
                    raw = json.dumps({"error_code": "response_too_large"}).encode()
                    status = 413
                self.send_response(status)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            else:
                with pairing.lock:
                    expired = bool(pairing.token and time.time() >= pairing.expires)
                    authorized = pairing.authorized(self.headers.get("X-LAN-Session"))
                    if (status == 200 and (pairing.project_access is not project_grant
                            or not authorized
                            or (project_grant.paused and not project_status_request))):
                        error_code = ("expired" if expired else
                                      ("paused" if project_grant.paused else "unauthorized"))
                        status, result = 403, {"error_code": error_code}
                        if project_grant.events and project_grant.events[-1].get("result") == "ok":
                            project_grant.events[-1]["result"] = "denied"
                    raw = json.dumps(result, ensure_ascii=False).encode("utf-8")
                    self.send_response(status)
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
            sent = self.sent = len(raw)
            self.failed = status != 200 or bool(result.get("exit_code") or result.get("timed_out"))
        except OSError:
            unknown = True
        journal.finish(ticket, status, result, sent, self.received_bytes, unknown)


class Server(ThreadingHTTPServer):
    # Allow bursts of short transfer connections alongside input and health probes.
    request_queue_size = 32
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, address, context):
        self.context = context
        self.pairing = Pairing()
        self.connections = set()
        self.connections_lock = threading.Lock()
        super().__init__(address, Handler)

    def get_request(self):
        sock, address = super().get_request()
        sock.settimeout(5)
        try:
            tls = self.context.wrap_socket(sock, server_side=True, do_handshake_on_connect=False)
            with self.connections_lock:
                self.connections.add(tls)
            return tls, address
        except BaseException:
            sock.close()
            raise

    def shutdown_request(self, request):
        with self.connections_lock:
            self.connections.discard(request)
        super().shutdown_request(request)

    def handle_error(self, request, client_address):
        # Handshake failures and certificate inspection can close early.
        pass

    def stop(self):
        errors = []
        for cleanup in (self.pairing.revoke, self.shutdown):
            try:
                cleanup()
            except Exception as exc:
                errors.append(exc)
        with self.connections_lock:
            for sock in list(self.connections):
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                except Exception as exc:
                    errors.append(exc)
                try:
                    sock.close()
                    self.connections.discard(sock)
                except Exception as exc:
                    errors.append(exc)
        try:
            self.server_close()
        except Exception as exc:
            errors.append(exc)
        if errors:
            raise RuntimeError("服务清理发生异常") from errors[0]


class Service:
    def __init__(self):
        self.journal = audit.Journal()
        self.server = None
        self.thread = None
        self.der = None
        self.binding = None

    def start(self, interface, ip, port):
        if self.server:
            raise ValueError("服务已启动")
        ip = lan.private_ip(ip)
        if (interface, ip) not in lan.interfaces():
            raise ValueError("网卡地址已变化，请重新选择")
        der, key = lan.certificate(ip)
        server = Server((ip, int(port)), lan.server_context(der, key))
        server.pairing.journal = self.journal
        self.server, self.der, self.binding = server, der, (interface, ip)
        self.thread = threading.Thread(target=server.serve_forever, daemon=True)
        self.thread.start()

    def check_binding(self):
        if self.server and self.binding not in lan.interfaces():
            self.stop()
            return False
        return bool(self.server)

    def stop(self):
        if self.server:
            self.server.stop()
            self.thread.join(timeout=5)
        self.server = self.thread = self.der = self.binding = None


def run_gui():
    import tkinter as tk
    from tkinter import ttk, messagebox

    from ..branding import set_window_icon
    root = tk.Tk()
    set_window_icon(root)
    root.title("RemoteCtl 临时局域网服务")
    service = Service()
    choices = []
    selected = tk.StringVar()
    port = tk.StringVar(value="8765")
    status = tk.StringVar(value="未监听")
    fingerprint = tk.StringVar(value="启动后显示证书指纹")
    pending = tk.StringVar()
    code = tk.StringVar()
    frame = ttk.Frame(root, padding=16)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text="选择私网网卡").pack(anchor="w")
    combo = ttk.Combobox(frame, textvariable=selected, state="readonly",
                         values=[f"{name} | {ip}" for name, ip in choices], width=48)
    combo.pack(fill="x")
    def refresh_interfaces():
        choices[:] = lan.interfaces()
        combo["values"] = [f"{name} | {ip}" for name, ip in choices]
        selected.set("")
    ttk.Button(frame, text="刷新私网网卡", command=refresh_interfaces).pack(fill="x")
    ttk.Label(frame, text="端口（0 自动）").pack(anchor="w")
    ttk.Entry(frame, textvariable=port).pack(fill="x")
    ttk.Label(frame, textvariable=status).pack(anchor="w")
    ttk.Label(frame, textvariable=fingerprint, wraplength=510).pack(anchor="w", pady=8)
    def start():
        try:
            name, ip = choices[combo.current()] if combo.current() >= 0 else (None, None)
            if not ip or not 0 <= int(port.get()) <= 65535:
                raise ValueError("请选择网卡和有效端口")
            service.start(name, ip, int(port.get()))
            port.set(str(service.server.server_address[1]))
            status.set(f"监听 {ip}:{port.get()}")
            fingerprint.set("SHA-256 " + lan.fingerprint(service.der))
        except (ValueError, OSError) as exc:
            messagebox.showerror("启动失败", str(exc))
    def stop():
        service.stop()
        status.set("未监听，授权已撤销")
        fingerprint.set("启动后显示证书指纹")
    ttk.Button(frame, text="启动", command=start).pack(fill="x")
    ttk.Button(frame, text="停止并撤销", command=stop).pack(fill="x")
    ttk.Label(frame, text="待配对申请").pack(anchor="w")
    requests = ttk.Combobox(frame, textvariable=pending, state="readonly", width=48)
    requests.pack(fill="x")
    ttk.Label(frame, text="核对控制端显示的六位码后输入").pack(anchor="w")
    ttk.Entry(frame, textvariable=code).pack(fill="x")
    def decide(allow):
        try:
            if not service.server or not pending.get():
                raise ValueError("请选择申请")
            ident, _ = pending.get().split(" | ")
            service.server.pairing.decide(ident, code.get(), allow)
            code.set("")
        except ValueError as exc:
            messagebox.showerror("配对", str(exc))
    ttk.Button(frame, text="允许", command=lambda: decide(True)).pack(fill="x")
    ttk.Button(frame, text="拒绝", command=lambda: decide(False)).pack(fill="x")
    def refresh():
        if service.server and not service.server.pairing.active:
            stop()
            status.set("对方已断开，共享已停止")
        elif service.server and not service.check_binding():
            status.set("网卡地址已变化，服务已停止")
            fingerprint.set("请重新选择网卡")
        values = []
        if service.server:
            values = [f"{ident} | {number}" for ident, number in service.server.pairing.visible()]
        requests["values"] = values
        if pending.get() not in values:
            pending.set("")
        root.after(1000, refresh)
    def close():
        stop()
        root.destroy()
    root.protocol("WM_DELETE_WINDOW", close)
    refresh()
    root.mainloop()
    return 0
