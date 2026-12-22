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


class Pairing:
    def __init__(self):
        self.lock = threading.RLock()
        self.pending = {}
        self.token = None
        self.expires = 0
        self.active = True
        self.attempts = []

    def _prune(self):
        now = time.time()
        self.pending = {k: v for k, v in self.pending.items() if v["expires"] > now}
        self.attempts = [t for t in self.attempts if now - t < 60]

    def begin(self, display_name=None):
        with self.lock:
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

    def decide(self, ident, code, allow):
        with self.lock:
            self._prune()
            item = self.pending.get(ident)
            if not self.active or self.token or not item or item["state"] != "pending":
                raise ValueError("申请已失效")
            if not hmac.compare_digest(item["code"], code):
                raise ValueError("核对码错误")
            item["state"] = "approved" if allow else "rejected"
            if allow:
                self.token = secrets.token_urlsafe(32)
                self.expires = min(time.time() + 3600, self.expires or float("inf"))
                for key, other in self.pending.items():
                    if key != ident:
                        other["state"] = "rejected"

    def claim(self, ident, secret):
        with self.lock:
            self._prune()
            item = self.pending.get(ident)
            if not self.active or not item or not hmac.compare_digest(
                    item["hash"], hashlib.sha256(secret.encode()).digest()):
                raise ValueError("申请无效")
            state = item["state"]
            if state == "approved":
                del self.pending[ident]
                return {"state": state, "token": self.token, "expires": self.expires}
            if state == "rejected":
                del self.pending[ident]
            return {"state": state}

    def authorized(self, token):
        with self.lock:
            return bool(self.active and self.token and time.time() < self.expires
                        and hmac.compare_digest(self.token, token or ""))

    def revoke(self):
        with self.lock:
            self.active = False
            self.token = None
            self.pending.clear()

    def visible(self):
        with self.lock:
            self._prune()
            return [(k, v["code"]) for k, v in self.pending.items() if v["state"] == "pending"]

    def details(self):
        with self.lock:
            self._prune()
            return [(k, v["code"], v.get("display_name") or "未提供名称")
                    for k, v in self.pending.items() if v["state"] == "pending"]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 2048 or self.headers.get("Transfer-Encoding"):
                raise ValueError()
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError()
            pairing = self.server.pairing
            if self.path == "/lan/pair" and (not data or set(data) == {"display_name"}):
                name = data.get("display_name")
                if name is not None and (not isinstance(name, str) or not 1 <= len(name) <= 64
                                         or not name.isprintable()):
                    raise ValueError()
                result = pairing.begin(name)
            elif self.path == "/lan/claim" and set(data) == {"id", "secret"}:
                result = pairing.claim(data["id"], data["secret"])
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
        except (ValueError, TypeError, KeyError, OSError, RecursionError):
            status, result = 403, {"error": "request rejected"}
        raw = json.dumps(result).encode()
        try:
            self.send_response(status)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        except OSError:
            pass


class Server(ThreadingHTTPServer):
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

    root = tk.Tk()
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
    ttk.Label(frame, text="端口").pack(anchor="w")
    ttk.Entry(frame, textvariable=port).pack(fill="x")
    ttk.Label(frame, textvariable=status).pack(anchor="w")
    ttk.Label(frame, textvariable=fingerprint, wraplength=510).pack(anchor="w", pady=8)
    def start():
        try:
            name, ip = choices[combo.current()] if combo.current() >= 0 else (None, None)
            if not ip or not 1 <= int(port.get()) <= 65535:
                raise ValueError("请选择网卡和有效端口")
            service.start(name, ip, int(port.get()))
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
        if service.server and not service.check_binding():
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
