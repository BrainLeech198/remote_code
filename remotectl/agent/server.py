"""被控端本机 HTTP 服务与授权存储。

只监听 127.0.0.1；公网入口由 Cloudflare Quick Tunnel 提供。
授权分两级：
  1) 配对授权：控制端发起配对，被控端 GUI 显示 6 位码，人工确认后签发会话 token；
  2) 高风险审批：exec/batch 需被控端 GUI 逐条允许，放行凭据一次性使用。
"""

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from ..core import envelope, manifest
from ..core.bus import dispatch
from ..platforms import get_provider

MAX_BODY = 8 * 1024 * 1024
PAIR_TTL = 300
APPROVAL_TTL = 120
HIGH_RISK = {"high", "mixed"}


def _fingerprint(action, args):
    raw = json.dumps({"action": action, "args": args or {}},
                     sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class AuthorizationStore:
    """线程安全的配对与审批状态机。"""

    def __init__(self, on_pair_request=None, on_approval_request=None):
        self._lock = threading.Lock()
        self._pairs = {}
        self._approvals = {}
        self._session_tokens = set()
        self.on_pair_request = on_pair_request or (lambda item: None)
        self.on_approval_request = on_approval_request or (lambda item: None)

    def create_pair(self, client_id, label=""):
        request_id = uuid.uuid4().hex
        code = "%06d" % secrets.randbelow(1_000_000)
        item = {
            "request_id": request_id,
            "code": code,
            "client_id": str(client_id or "unknown"),
            "label": str(label or ""),
            "status": "pending",
            "created": time.time(),
            "expires_at": time.time() + PAIR_TTL,
            "token": None,
        }
        with self._lock:
            self._pairs[request_id] = item
        self.on_pair_request(dict(item))
        return {"request_id": request_id, "code": code, "expires_in": PAIR_TTL}

    def pair_status(self, request_id):
        with self._lock:
            item = self._pairs.get(str(request_id))
            if not item:
                return {"status": "not_found"}
            if item["status"] == "pending" and time.time() > item["expires_at"]:
                item["status"] = "expired"
            return {
                "status": item["status"],
                "code": item["code"],
                "label": item["label"],
                "token": item["token"] if item["status"] == "approved" else None,
                "expires_at": item["expires_at"],
            }

    def decide_pair(self, request_id, code, approve):
        with self._lock:
            item = self._pairs.get(str(request_id))
            if not item:
                return False, "pair request not found"
            if item["status"] != "pending":
                return False, "pair request is %s" % item["status"]
            if time.time() > item["expires_at"]:
                item["status"] = "expired"
                return False, "pair request expired"
            if str(code) != item["code"]:
                return False, "pairing code mismatch"
            if approve:
                item["status"] = "approved"
                item["token"] = secrets.token_urlsafe(32)
                self._session_tokens.add(item["token"])
            else:
                item["status"] = "rejected"
            return True, item["status"]

    def create_approval(self, action, args, client_id=""):
        approval_id = uuid.uuid4().hex
        item = {
            "approval_id": approval_id,
            "action": action,
            "args": args or {},
            "fingerprint": _fingerprint(action, args),
            "client_id": str(client_id or "unknown"),
            "status": "pending",
            "created": time.time(),
            "expires_at": time.time() + APPROVAL_TTL,
            "token": None,
        }
        with self._lock:
            self._approvals[approval_id] = item
        self.on_approval_request(dict(item))
        return {"approval_id": approval_id, "expires_in": APPROVAL_TTL}

    def approval_status(self, approval_id):
        with self._lock:
            item = self._approvals.get(str(approval_id))
            if not item:
                return {"status": "not_found"}
            if item["status"] == "pending" and time.time() > item["expires_at"]:
                item["status"] = "expired"
            return {
                "status": item["status"],
                "action": item["action"],
                "token": item["token"] if item["status"] == "approved" else None,
            }

    def decide_approval(self, approval_id, approve):
        with self._lock:
            item = self._approvals.get(str(approval_id))
            if not item:
                return False, "approval not found"
            if item["status"] != "pending":
                return False, "approval is %s" % item["status"]
            if time.time() > item["expires_at"]:
                item["status"] = "expired"
                return False, "approval expired"
            if approve:
                item["status"] = "approved"
                item["token"] = secrets.token_urlsafe(24)
            else:
                item["status"] = "rejected"
            return True, item["status"]

    def consume_approval(self, approval_id, token, action, args):
        with self._lock:
            item = self._approvals.get(str(approval_id))
            if not item:
                return False, "approval not found"
            if item["status"] != "approved":
                return False, "approval is %s" % item["status"]
            if not hmac.compare_digest(str(token or ""), item["token"] or ""):
                return False, "invalid approval token"
            if item["fingerprint"] != _fingerprint(action, args):
                return False, "approval does not match request"
            if time.time() > item["expires_at"]:
                item["status"] = "expired"
                return False, "approval expired"
            item["status"] = "consumed"
            return True, "ok"

    def has_session_token(self, token):
        if not token:
            return False
        with self._lock:
            return token in self._session_tokens

    def pending_items(self):
        now = time.time()
        with self._lock:
            pairs = [dict(item) for item in self._pairs.values()
                     if item["status"] == "pending" and now <= item["expires_at"]]
            approvals = [dict(item) for item in self._approvals.values()
                         if item["status"] == "pending" and now <= item["expires_at"]]
        return {"pairs": pairs, "approvals": approvals}


class AgentHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self):
        token = getattr(self.server, "agent_token", "")
        supplied = self.headers.get("X-Token", "")
        if token and hmac.compare_digest(supplied, token):
            return True
        return self.server.auth.has_session_token(supplied)

    def _host_info(self):
        return {
            "host": os.environ.get("COMPUTERNAME") or os.environ.get("HOSTNAME"),
            "user": os.environ.get("USERNAME") or os.environ.get("USER"),
        }

    def _query(self):
        return parse_qs(urlsplit(self.path).query)

    def _read_body(self):
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
        except ValueError:
            return None
        if length > MAX_BODY:
            return None
        raw = self.rfile.read(length) if length else b""
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {"cmd": raw.decode("utf-8", "replace")}

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/ping":
            self._send(200, envelope.success(self._host_info(), action="ping"))
            return
        if path == "/manifest":
            self._send(200, envelope.success(
                manifest.build(self.server.provider.platform), action="manifest"))
            return
        if path == "/pair/status":
            request_id = self._query().get("request_id", [None])[0]
            self._send(200, envelope.success(
                self.server.auth.pair_status(request_id), action="pair.status"))
            return
        if path == "/approval/status":
            approval_id = self._query().get("approval_id", [None])[0]
            self._send(200, envelope.success(
                self.server.auth.approval_status(approval_id), action="approval.status"))
            return
        if not self._authorized():
            self._send(403, envelope.failure("unauthorized", "invalid or missing X-Token"))
            return
        if path == "/health":
            self._send(200, dispatch("health", provider=self.server.provider))
            return
        if path == "/pending":
            self._send(200, envelope.success(
                self.server.auth.pending_items(), action="pending"))
            return
        self._send(404, envelope.failure("not_found", "unknown path: %s" % path))

    def do_POST(self):
        path = urlsplit(self.path).path
        if path in ("/pair/request", "/pair/decide", "/approval/decide"):
            self._send(200, self._handle_local_auth(path))
            return
        if not self._authorized():
            self._send(403, envelope.failure("unauthorized", "invalid or missing X-Token"))
            return
        if path not in ("/exec", "/action"):
            self._send(404, envelope.failure("not_found", "unknown path: %s" % path))
            return
        request = self._read_body()
        if not isinstance(request, dict):
            self._send(400, envelope.failure("bad_request", "request must be JSON object"))
            return
        action = request.get("action")
        args = request.get("args")
        if action is None:
            if request.get("cmd"):
                action, args = "exec", {
                    "cmd": request.get("cmd"),
                    "cwd": request.get("cwd"),
                    "timeout": request.get("timeout", 300),
                }
            else:
                self._send(400, envelope.failure("bad_request", "action is required"))
                return

        approval_id = request.get("approval_id")
        approval_token = request.get("approval_token")
        already_approved = False
        if approval_id or approval_token:
            ok, detail = self.server.auth.consume_approval(
                approval_id, approval_token, action, args)
            if not ok:
                self._send(403, envelope.failure("unauthorized", detail, action=action))
                return
            already_approved = True

        definition = manifest.get(action)
        if not already_approved and definition and definition.get("risk") in HIGH_RISK:
            pending = self.server.auth.create_approval(
                action, args or {}, client_id="controller")
            self._send(200, envelope.failure(
                "approval_required",
                "高风险动作需要被控端 GUI 授权",
                data={"approval_id": pending["approval_id"],
                      "poll_path": "/approval/status",
                      "expires_in": pending["expires_in"]},
                action=action))
            return

        self._send(200, dispatch(action, args or {}, provider=self.server.provider))

    def _handle_local_auth(self, path):
        """本地 GUI 使用的授权接口，绑定 localhost，不做 token 校验。"""
        payload = self._read_body()
        if not isinstance(payload, dict):
            return envelope.failure("bad_request", "request must be JSON object")
        if path == "/pair/request":
            return envelope.success(
                self.server.auth.create_pair(
                    payload.get("client_id"), payload.get("label", "")),
                action="pair.request")
        if path == "/pair/decide":
            ok, status = self.server.auth.decide_pair(
                payload.get("request_id"), payload.get("code"),
                bool(payload.get("approve")))
            if not ok:
                return envelope.failure("bad_request", status, action="pair.decide")
            return envelope.success({"status": status}, action="pair.decide")
        if path == "/approval/decide":
            ok, status = self.server.auth.decide_approval(
                payload.get("approval_id"), bool(payload.get("approve")))
            if not ok:
                return envelope.failure("bad_request", status, action="approval.decide")
            return envelope.success({"status": status}, action="approval.decide")
        return envelope.failure("not_found", "unknown path")

    def log_message(self, fmt, *args):
        return


def create_server(port=8765, token=None, host="127.0.0.1",
                  on_pair_request=None, on_approval_request=None):
    """创建被控端服务实例。"""
    if not token:
        raise ValueError("agent token is required")
    server = ThreadingHTTPServer((host, port), AgentHandler)
    server.agent_token = token
    server.provider = get_provider()
    server.auth = AuthorizationStore(on_pair_request, on_approval_request)
    return server
