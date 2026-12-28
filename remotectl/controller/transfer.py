"""Pinned LAN binary transport and bounded-memory, restartable copy loop."""
import base64
import http.client
import json
import ssl
import threading
import time

from ..agent.transfer import CHUNK, TransferError, check_hash, validate_size
from ..core import lan


class RemoteFolder:
    def __init__(self, profile):
        self.profile = profile
        self.record = lan.load_record(profile)
        self.grant = None
        opened = self.request("open", ".")
        self.grant = opened["grant"]
        self.writable = opened["writable"] is True
        if not isinstance(self.grant, str) or len(self.grant) != 32:
            raise TransferError("invalid_response")

    def request(self, action, path, block=b"", **params):
        record = lan.load_record(self.profile)
        if record != self.record:
            raise TransferError("session_changed")
        meta = json.dumps(dict(action=action, path=path, grant=self.grant, **params), ensure_ascii=False).encode()
        if len(meta) > 8191:
            raise TransferError("invalid_path")
        raw = lan.request(record["ip"], record["port"], base64.b64decode(record["der"], validate=True),
                          "/lan/transfer", meta + b"\n" + block, record["token"], timeout=60)
        if action == "read":
            return raw
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise TransferError("invalid_response")
        return data

    def info(self, path, guard=lambda: None):
        guard()
        result = self.request("info", path)
        validate_size(result["size"])
        check_hash(result["sha256"])
        return result

    def read(self, path, offset, size=None):
        return self.request("read", path, offset=offset, size=size)

    def listing(self, path, offset=0):
        return self.request("list", path, offset=offset)

    def mkdir(self, path):
        return self.request("mkdir", path)

    def resume(self, path, digest, size, reset=False):
        return self.request("resume", path, sha256=digest, size=size, reset=reset)

    def append(self, path, digest, size, offset, block):
        return self.request("append", path, block, sha256=digest, size=size, offset=offset)

    def commit(self, path, digest, size, overwrite=False, guard=lambda: None):
        guard()
        return self.request("commit", path, sha256=digest, size=size, overwrite=overwrite)


class Copy:
    def __init__(self, rate=0, timeout=3600):
        self.cancelled = threading.Event()
        self.paused = threading.Event()
        self.rate = rate
        self.timeout = timeout
        self.status = "等待执行"
        self.size = self.offset = self.speed = self.retries = 0
        self.error = None
        self.result = None

    def guard(self):
        while self.paused.is_set() and not self.cancelled.wait(.1):
            if time.monotonic() >= self.deadline:
                raise TransferError("timeout")
        if self.cancelled.is_set():
            raise TransferError("cancelled")
        if time.monotonic() >= self.deadline:
            raise TransferError("timeout")

    def run(self, source, target, path, dest, *, overwrite=False, reset=False):
        self.deadline = time.monotonic() + self.timeout
        try:
            self.status = "校验源文件"
            info = source.info(path, self.guard)
            self.size = size = info["size"]
            digest = info["sha256"]
            self.guard()
            offset = target.resume(dest, digest, size, reset)["offset"]
            validate_size(offset)
            if offset > size:
                raise TransferError("invalid_offset")
            self.offset = initial = offset
            started = time.monotonic()
            self.status = "传输中"
            while self.offset < size:
                self.guard()
                try:
                    block = source.read(path, self.offset, size) if isinstance(source, RemoteFolder) else source.read(path, self.offset)
                    if len(block) != min(CHUNK, size - self.offset):
                        raise TransferError("source_changed")
                    self.guard()
                    reply = target.append(dest, digest, size, self.offset, block)
                    if reply.get("offset") != self.offset + len(block):
                        raise TransferError("invalid_offset")
                    self.offset += len(block)
                except ssl.SSLError:
                    raise
                except (TimeoutError, ConnectionError, http.client.HTTPException):
                    if self.retries >= 3:
                        raise
                    self.retries += 1
                    self.cancelled.wait(.5 * 2**self.retries)
                    self.guard()
                    # A write may have succeeded. Ask the destination before any retry.
                    actual = target.resume(dest, digest, size)["offset"]
                    if actual not in (self.offset, min(size, self.offset + CHUNK)):
                        raise TransferError("invalid_offset")
                    self.offset = actual
                moved = self.offset - initial
                if self.rate:
                    delay = moved / self.rate - (time.monotonic() - started)
                    if delay > 0:
                        self.cancelled.wait(min(delay, max(0, self.deadline-time.monotonic())))
                self.speed = round(moved / max(.001, time.monotonic()-started))
            self.status = "校验目标"
            self.guard()
            try:
                result = target.commit(dest, digest, size, overwrite, self.guard)
            except (TimeoutError, ConnectionError, http.client.HTTPException):
                self.status = "结果未知"
                raise
            if result.get("sha256") != digest or result.get("size") != size:
                raise TransferError("checksum_mismatch")
            self.status = "完成"
            self.result = {"path": dest, "size": size, "sha256": digest}
            return self.result
        except Exception as exc:
            self.error = getattr(exc, "code", "transfer_interrupted")
            if self.status != "结果未知":
                self.status = "已取消" if self.error == "cancelled" else "失败"
            raise
