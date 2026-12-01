"""被控端本机 HTTP 服务。

只监听 127.0.0.1；公网可达性由 Cloudflare Quick Tunnel 提供。
/exec 接受带 X-Token 的动作请求，统一走 core.bus.dispatch。
"""

import hmac
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from ..core import envelope, manifest
from ..core.bus import dispatch
from ..platforms import get_provider

MAX_BODY = 8 * 1024 * 1024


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
        return bool(token) and hmac.compare_digest(supplied, token)

    def _host_info(self):
        return {
            "host": os.environ.get("COMPUTERNAME") or os.environ.get("HOSTNAME"),
            "user": os.environ.get("USERNAME") or os.environ.get("USER"),
        }

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/ping":
            self._send(200, envelope.success(self._host_info(), action="ping"))
            return
        if path == "/manifest":
            self._send(200, envelope.success(
                manifest.build(self.server.provider.platform), action="manifest"))
            return
        if not self._authorized():
            self._send(403, envelope.failure("unauthorized", "invalid or missing X-Token"))
            return
        if path == "/health":
            self._send(200, dispatch("health", provider=self.server.provider))
            return
        self._send(404, envelope.failure("not_found", "unknown path: %s" % path))

    def do_POST(self):
        if not self._authorized():
            self._send(403, envelope.failure("unauthorized", "invalid or missing X-Token"))
            return
        path = self.path.split("?", 1)[0]
        if path not in ("/exec", "/action"):
            self._send(404, envelope.failure("not_found", "unknown path: %s" % path))
            return
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
        except ValueError:
            self._send(400, envelope.failure("bad_request", "invalid Content-Length"))
            return
        if length > MAX_BODY:
            self._send(413, envelope.failure("bad_request", "request too large"))
            return
        raw = self.rfile.read(length) if length else b""
        request = self._parse_request(raw)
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
        result = dispatch(action, args or {}, provider=self.server.provider)
        self._send(200, result)

    @staticmethod
    def _parse_request(raw):
        if not raw:
            return {"error": "empty"}
        try:
            return json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {"cmd": raw.decode("utf-8", "replace")}

    def log_message(self, fmt, *args):
        return


def create_server(port=8765, token=None, host="127.0.0.1"):
    """创建被控端服务实例。"""
    if not token:
        raise ValueError("agent token is required")
    server = ThreadingHTTPServer((host, port), AgentHandler)
    server.agent_token = token
    server.provider = get_provider()
    return server
