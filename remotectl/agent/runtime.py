"""被控端运行时：统一管理本地服务与隧道生命周期。

CLI 与 GUI 共用这一层，避免两处重复实现启动/停止逻辑。
"""

import threading
import time

from . import tunnel
from .server import create_server
from ..core import session, ports


class AgentRuntime:
    def __init__(self, port=8765, token=None, use_tunnel=False,
                 on_log=None, on_status=None, on_url=None,
                 on_pair_request=None, on_approval_request=None):
        self.port = int(port)
        self.token = token or session.load_agent_token()
        self.use_tunnel = bool(use_tunnel)
        self.on_log = on_log or (lambda text: None)
        self.on_status = on_status or (lambda text: None)
        self.on_url = on_url or (lambda url: None)
        self.on_pair_request = on_pair_request or (lambda item: None)
        self.on_approval_request = on_approval_request or (lambda item: None)

        self.server = None
        self.worker = None
        self.process = None
        self.url = None
        self._holder = None
        self._stop_event = threading.Event()

    def _log(self, text):
        self.on_log(text)

    def _status(self, text):
        self.on_status(text)

    def start(self, fallback=lambda: False):
        """启动本地服务；如启用隧道则异步等待 URL。"""
        if self.server is not None:
            return self.url
        self._stop_event.clear()
        def listen(port):
            return create_server(port=port, token=self.token, on_pair_request=self.on_pair_request,
                                 on_approval_request=self.on_approval_request)

        self.server = ports.bind_local(listen, self.port, fallback)
        self.port = self.server.server_address[1]
        self.worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.worker.start()
        self._log("agent listening on 127.0.0.1:%d" % self.port)
        self._status("running")

        if self.use_tunnel:
            self._status("starting-tunnel")
            try:
                self.process, self._holder = tunnel.start_tunnel(self.port)
                threading.Thread(target=self._watch_tunnel, daemon=True).start()
            except Exception as exc:
                self._log("tunnel failed: %s" % exc)
                self._status("tunnel-error")
        return self.url

    def _watch_tunnel(self):
        deadline = time.time() + 60
        while not self._stop_event.is_set() and time.time() < deadline:
            if self._holder and self._holder.get("url"):
                self.url = self._holder["url"]
                self._log("AGENT_URL=" + self.url)
                self._status("running")
                self.on_url(self.url)
                return
            if self.process is not None and self.process.poll() is not None:
                break
            time.sleep(0.25)
        if not self.url and not self._stop_event.is_set():
            self._log("tunnel URL not ready; check network or cloudflared")
            self._status("tunnel-error")

    def wait_for_url(self, timeout=60):
        """同步等待隧道 URL；无隧道时立即返回 None。"""
        if not self.use_tunnel:
            return None
        deadline = time.time() + timeout
        while time.time() < deadline and self.url is None:
            if self.process is not None and self.process.poll() is not None:
                break
            time.sleep(0.25)
        return self.url

    def stop(self):
        self._stop_event.set()
        self.url = None
        try:
            if self.process is not None:
                tunnel.stop_tunnel(self.process)
                self.process = None
                self._log("tunnel stopped")
        finally:
            # A failed tunnel stop must never strand the local listener.
            if self.server is not None:
                try:
                    self.server.shutdown()
                finally:
                    self.server.server_close()
                    self.server = None
                self._log("agent stopped")
        self._status("stopped")

    def is_running(self):
        return self.server is not None
