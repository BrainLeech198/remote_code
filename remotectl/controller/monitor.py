"""Read-only session monitor. Never retry commands or follow a changed profile."""
import base64
import random
import ssl
import threading
import time

from ..core import lan
from ..core.metrics import Metrics
import http.client


class Monitor:
    def __init__(self, name, prefs=None):
        self.prefs = prefs or {}
        self.name = name
        self.metrics = Metrics()
        self.stop = threading.Event()
        self.status = "正在建立连接"
        self.last_error = None
        self.reason = ""
        self.attempt = self.recoveries = self.next_at = 0
        self.remote = {}
        self.target = None
        self.previous = None
        self.session = None
        self.control = None
        self.thread = threading.Thread(target=self.run, daemon=True)

    def probe(self):
        record = lan.load_record(self.name)
        target = (record["ip"], record["port"], base64.b64decode(record["der"]), record["token"], record.get("source_ip"))
        if self.target is None:
            self.target = target
        if self.target != target:
            raise ValueError("会话身份已变化")
        started = time.monotonic()
        reply = lan.request(*target[:3], "/lan/heartbeat", {"previous_ms": self.previous},
                            target[3], timeout=self.prefs.get("timeout", 4), source_ip=record.get("source_ip"))
        elapsed = round(1000 * (time.monotonic() - started), 2)
        if reply.get("protocol") != 1 or self.session and self.session != reply["session"]:
            raise ValueError("会话或协议不匹配")
        self.session = reply["session"]
        self.control = reply["control"]
        self.previous = elapsed
        self.metrics.beat(elapsed)
        remote = reply["metrics"]
        previous = self.remote
        if previous:
            with self.metrics.lock:
                self.metrics.buckets.append([int(time.monotonic()), remote["down"] or 0, remote["up"] or 0,
                                             remote["failures"] - previous["failures"]])
        self.remote = {**remote, "sent": remote["received"], "received": remote["sent"],
                       "up": remote["down"], "down": remote["up"]}
        if self.attempt:
            self.recoveries += 1
        self.status = "已暂停" if reply.get("paused") else ("已授权" if self.control else "已连接")
        self.reason = ""
        self.attempt = self.next_at = 0

    def run(self):
        while not self.stop.is_set():
            try:
                self.probe()
                delay = self.prefs.get("heartbeat", 3)
            except ssl.SSLError:
                self.status = "TLS 错误，请重新核对证书"
                break
            except lan.LanRequestError:
                self.status = "对方拒绝心跳，请检查授权或升级对端"
                break
            except FileNotFoundError:
                self.status = "会话不存在"
                break
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                self.status = "授权已过期" if "过期" in str(exc) else "会话或协议变化，请重新确认"
                break
            except (OSError, http.client.HTTPException) as exc:
                self.metrics.beat(None)
                self.previous = None
                self.reason = "连接超时" if isinstance(exc, TimeoutError) else "无法连接"
                self.last_error = (time.time(), self.reason)
                if not self.prefs.get("retry", True) or self.attempt >= 6:
                    self.status = "已断开"
                    break
                delay = min(30, 2**self.attempt * random.uniform(.85, 1.15))
                self.next_at = time.monotonic() + delay
                self.attempt += 1
                self.status = "正在重连"
            self.stop.wait(delay)
        if not self.stop.is_set() and self.status != "已断开":
            self.last_error = (time.time(), self.status)

    def snapshot(self, interval):
        values = self.metrics.snapshot(interval, True)
        if not self.remote:
            for key in ("sent", "received", "up", "down", "active", "requests", "failures"):
                values[key] = None
        for key in ("sent", "received", "up", "down", "active", "requests", "failures"):
            if key in self.remote:
                values[key] = self.remote[key]
        active = self.remote.get("active_tasks")
        values["active_tasks"] = active if type(active) is int and 0 <= active <= 2048 else None
        if self.status not in ("已授权", "已连接", "已暂停"):
            values.update(up=None, down=None, active=None, active_tasks=None, rtt=None)
        return values
