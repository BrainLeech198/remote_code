"""控制端本地 HTTP API。

供只能发 HTTP 请求、不能执行 shell 的 AI agent 调用。
只监听 127.0.0.1；可选 --api-token 增加本地认证。
"""

import hmac
import json
import sys
from http.server import BaseHTTPRequestHandler
from ..core import ports
from types import SimpleNamespace

from ..core import envelope, manifest, session
from .client import RemoteClient

MAX_BODY = 8 * 1024 * 1024


class ControllerAPIHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self):
        expected = getattr(self.server, "api_token", None)
        if not expected:
            return True
        return hmac.compare_digest(self.headers.get("X-Token", ""), expected)

    def _client(self, payload):
        args = SimpleNamespace(
            profile=payload.get("profile"),
            url=payload.get("url"),
            token=payload.get("token"),
        )
        return RemoteClient.from_args(args)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if not self._authorized():
            self._send(403, envelope.failure("unauthorized", "invalid or missing X-Token"))
            return
        if path == "/api/manifest":
            self._send(200, envelope.success(manifest.build(), action="manifest"))
            return
        if path == "/api/sessions":
            self._send(200, envelope.success(session.list_profiles(), action="session.list"))
            return
        if path in ("/api/health", "/api/capabilities"):
            action = path.split("/")[-1]
            client, error = self._client({})
            result = error or client.call(action)
            self._send(200, result)
            return
        self._send(404, envelope.failure("not_found", "unknown path: %s" % path))

    def do_POST(self):
        if not self._authorized():
            self._send(403, envelope.failure("unauthorized", "invalid or missing X-Token"))
            return
        path = self.path.split("?", 1)[0]
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
        except ValueError:
            self._send(400, envelope.failure("bad_request", "invalid Content-Length"))
            return
        if length > MAX_BODY:
            self._send(413, envelope.failure("bad_request", "request too large"))
            return
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            self._send(400, envelope.failure("bad_request", "invalid JSON body"))
            return
        if not isinstance(payload, dict):
            self._send(400, envelope.failure("bad_request", "body must be an object"))
            return

        if path == "/api/session":
            name, url, token = payload.get("name"), payload.get("url"), payload.get("token")
            if not all(isinstance(value, str) and value for value in (name, url, token)):
                self._send(400, envelope.failure("bad_request", "name, url, token required"))
                return
            self._send(200, envelope.success(
                session.set_profile(name, url, token), action="session.set"))
            return

        if path == "/api/exec":
            cmd = payload.get("cmd")
            if not isinstance(cmd, str) or not cmd.strip():
                self._send(400, envelope.failure("bad_request", "cmd required"))
                return
            client, error = self._client(payload)
            result = error or client.exec_command(
                cmd, cwd=payload.get("cwd"), timeout=payload.get("timeout", 300))
            self._send(200, result)
            return

        if path == "/api/action":
            action = payload.get("action")
            if not isinstance(action, str) or not action:
                self._send(400, envelope.failure("bad_request", "action required"))
                return
            client, error = self._client(payload)
            result = error or client.call(action, payload.get("args") or {})
            self._send(200, result)
            return

        self._send(404, envelope.failure("not_found", "unknown path: %s" % path))

    def log_message(self, fmt, *args):
        return


def create_api_server(port=8790, api_token=None, host="127.0.0.1"):
    server = ports.LocalServer((host, port), ControllerAPIHandler)
    server.api_token = api_token
    return server


def run_api(args):
    try:
        server = ports.bind_local(lambda port: create_api_server(port=port, api_token=args.api_token),
                                  args.port, lambda: getattr(args, "auto_port", False))
    except OSError as exc:
        print(ports.failure(args.port, exc), file=sys.stderr)
        return 1
    print("controller api: http://127.0.0.1:%d" % server.server_address[1], flush=True)
    print("endpoints: /api/manifest /api/health /api/capabilities /api/action "
          "/api/exec /api/session /api/sessions", flush=True)
    if args.api_token:
        print("local API requires X-Token header", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopping ...", flush=True)
    finally:
        server.server_close()
    return 0
