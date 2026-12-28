"""Opt-in, interface-scoped DNS-SD hints. Records never authorize a connection."""

from dataclasses import dataclass
import socket
import threading
import time
import uuid

from .lan import private_ip

SERVICE = "_remotectl._tcp.local."


@dataclass(frozen=True)
class Device:
    key: str
    name: str
    ip: str
    port: int
    expires: float


def device_from_info(key, info, now=None):
    try:
        addresses = info.parsed_addresses()
        ip = next(private_ip(address) for address in addresses
                  if _private(address))
        name = info.properties.get(b"name", b"").decode("utf-8")
        if not name or len(name) > 64 or not name.isprintable() or not 1 <= info.port <= 65535:
            return None
        ttl = min(120, max(1, info.other_ttl))
        return Device(key, name, ip, info.port, (time.monotonic() if now is None else now) + ttl)
    except (ValueError, UnicodeError, StopIteration, AttributeError, TypeError):
        return None


def _private(address):
    try:
        private_ip(address)
        return True
    except ValueError:
        return False


class Discovery:
    def __init__(self):
        self.lock = threading.Lock()
        self.devices = {}
        self.zc = self.browser = self.info = None
        self.local_name = None
        self.generation = 0
        self.worker = None
        self.stopping = None

    def start(self, ip, name, port=None, *, browse=True):
        from zeroconf import Zeroconf, ServiceInfo, ServiceBrowser, IPVersion

        ip = private_ip(ip)
        if not name or len(name) > 64 or not name.isprintable():
            raise ValueError("请输入有效显示名")
        if self.zc:
            raise ValueError("发现已启动")
        self.generation += 1
        generation = self.generation
        local_name = uuid.uuid4().hex + "." + SERVICE
        self.local_name = local_name
        owner = self

        class Listener:
            def add_service(self, zc, type_, name_):
                if name_ == local_name:
                    return
                try:
                    info = zc.get_service_info(type_, name_, timeout=1500)
                except Exception:
                    return
                device = device_from_info(name_, info) if info else None
                with owner.lock:
                    if owner.generation == generation:
                        if device:
                            if name_ in owner.devices or len(owner.devices) < 128:
                                owner.devices[name_] = device
                        else:
                            owner.devices.pop(name_, None)

            def update_service(self, zc, type_, name_):
                self.add_service(zc, type_, name_)

            def remove_service(self, zc, type_, name_):
                with owner.lock:
                    if owner.generation == generation:
                        owner.devices.pop(name_, None)

        try:
            self.zc = Zeroconf(interfaces=[ip], ip_version=IPVersion.V4Only)
            if port is not None:
                self.info = ServiceInfo(SERVICE, local_name, addresses=[socket.inet_aton(ip)],
                                        port=int(port), properties={"name": name},
                                        server=uuid.uuid4().hex + ".local.")
                self.zc.register_service(self.info)
            if not browse:
                return
            self.browser = ServiceBrowser(self.zc, SERVICE, Listener())
            self.stopping = threading.Event()
            self.worker = threading.Thread(target=self._refresh,
                                           args=(self.zc, generation, self.stopping), daemon=True)
            self.worker.start()
        except Exception:
            self.stop()
            raise

    def _refresh(self, zc, generation, stopping):
        while not stopping.wait(30):
            with self.lock:
                keys = list(self.devices)
            for key in keys:
                if stopping.is_set():
                    return
                try:
                    info = zc.get_service_info(SERVICE, key, timeout=1000)
                    device = device_from_info(key, info) if info else None
                except Exception:
                    device = None
                with self.lock:
                    if self.generation == generation and key in self.devices:
                        if device:
                            self.devices[key] = device
                        else:
                            self.devices.pop(key, None)

    def snapshot(self):
        with self.lock:
            now = time.monotonic()
            self.devices = {k: v for k, v in self.devices.items() if v.expires > now}
            return sorted(self.devices.values(), key=lambda d: (d.name, d.ip, d.port, d.key))

    def stop(self):
        with self.lock:
            self.generation += 1
            self.devices.clear()
        browser, zc, info = self.browser, self.zc, self.info
        worker, stopping = self.worker, self.stopping
        errors = []
        if stopping:
            stopping.set()
        if worker:
            try:
                worker.join(timeout=2)
            except Exception as exc:
                errors.append(exc)
        if browser:
            try:
                browser.cancel()
            except Exception as exc:
                errors.append(exc)
        if zc:
            if info:
                try:
                    zc.unregister_service(info)
                except Exception as exc:
                    errors.append(exc)
            try:
                zc.close()
            except Exception as exc:
                errors.append(exc)
            else:
                self.browser = self.zc = self.info = self.local_name = None
        if not worker or not worker.is_alive():
            self.worker = self.stopping = None
        else:
            errors.append(RuntimeError("发现刷新任务尚未结束"))
        if errors:
            raise RuntimeError("发现清理发生异常") from errors[0]
