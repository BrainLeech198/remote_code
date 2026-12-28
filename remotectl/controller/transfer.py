"""Pinned LAN binary transport and bounded-memory, restartable copy loop."""
import base64
import http.client
import json
from pathlib import PurePosixPath
import ssl
import threading
import time

from ..agent.transfer import CHUNK, TransferError, check_hash, validate_size, compress, decompress
from ..core import lan


def child(base, name):
    if not isinstance(name, str) or not name or name in (".", "..") or "/" in name or "\\" in name:
        raise ValueError("invalid_path")
    return name if base == "." else base + "/" + name


def entries(folder, path):
    offset = 0
    while True:
        page = folder.listing(path, offset)
        for item in page["entries"]:
            child(path, item["name"])
            if item["type"] in ("file", "directory"):
                yield item
        nxt = page["next_offset"]
        if nxt is None:
            return
        if type(nxt) is not int or not offset < nxt <= 5000:
            raise ValueError("invalid_page")
        offset = nxt


class RemoteFolder:
    def __init__(self, profile):
        self.profile = profile
        self.record = lan.load_record(profile)
        self.grant = None
        opened = self.request("open", ".")
        self.grant = opened["grant"]
        self.manage = opened.get("manage") is True
        self.compression = opened.get("compression") is True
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
                          "/lan/transfer", meta + b"\n" + block, record["token"], timeout=60, source_ip=record.get("source_ip"))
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

    def read(self, path, offset, size=None, compressed=False):
        packed = compressed and self.compression
        block = self.request("read", path, offset=offset, size=size, compressed=packed)
        return decompress(block) if packed else block

    def manage_entry(self, path, directory, new_name=None):
        action = "rename" if new_name is not None else "delete"
        return self.request(action, path, directory=directory, new_name=new_name)

    def listing(self, path, offset=0):
        return self.request("list", path, offset=offset)

    def mkdir(self, path):
        return self.request("mkdir", path)

    def resume(self, path, digest, size, reset=False):
        return self.request("resume", path, sha256=digest, size=size, reset=reset)

    def append(self, path, digest, size, offset, block, compressed=False):
        packed = compressed and self.compression
        return self.request("append", path, compress(block) if packed else block,
                            sha256=digest, size=size, offset=offset, compressed=packed)

    def commit(self, path, digest, size, overwrite=False, guard=lambda: None):
        guard()
        return self.request("commit", path, sha256=digest, size=size, overwrite=overwrite)


class Copy:
    def __init__(self, rate=0, timeout=3600, compressed=False):
        self.compressed = compressed
        self.cancelled = threading.Event()
        self.paused = threading.Event()
        self.rate = rate
        self.timeout = timeout
        self.status = "等待执行"
        self.size = self.offset = self.speed = self.retries = 0
        self.error = None
        self.result = None
        self.manifest = []
        self.current_file = None

    def guard(self):
        while self.paused.is_set() and not self.cancelled.wait(.1):
            if time.monotonic() >= self.deadline:
                raise TransferError("timeout")
        if self.cancelled.is_set():
            raise TransferError("cancelled")
        if time.monotonic() >= self.deadline:
            raise TransferError("timeout")

    def run(self, source, target, path, dest, *, overwrite=False, reset=False, policy=None,
            directory=False, paths=None):
        self.deadline = time.monotonic() + self.timeout
        self.status = "扫描目录" if directory or paths else "准备传输"
        try:
            if not directory and not paths:
                result = self.single(source, target, path, dest, overwrite, reset, policy)
                self.result = result
                self.status = "已跳过" if result.get("skipped") else "完成"
                return result
            if dest != ".":
                self.guard()
                if policy != "比较差异":
                    target.mkdir(dest)
            if paths:
                items = [(src, child(dest, PurePosixPath(src).name)) for src in paths]
            else:
                items = []
                for relative, item in walk(source, path, self.guard):
                    self.guard()
                    mapped = child_path(dest, relative)
                    if item["type"] == "directory":
                        if policy != "比较差异":
                            target.mkdir(mapped)
                    else:
                        items.append((child_path(path,relative), mapped))
            self.total_files = len(items)
            for src, dst in items:
                self.guard()
                self.current_file = src
                self.manifest.append(self.single(source,target,src,dst,overwrite,reset,policy))
            self.result = {"path":dest,"files":len(items),
                           "size":sum(entry.get("size",0) for entry in self.manifest),
                           "skipped":sum(bool(entry.get("skipped")) for entry in self.manifest)}
            self.status = "完成"
            return self.result
        except Exception as exc:
            self.error = getattr(exc, "code", "disk_space_insufficient" if getattr(exc, "errno", 0)==28
                                 else "transfer_interrupted")
            if self.status != "结果未知":
                self.status = "已取消" if self.error == "cancelled" else "失败"
            raise

    def single(self, source, target, path, dest, overwrite, reset, policy):
        self.size = self.offset = self.speed = 0
        self.guard()
        if policy:
            target_path = PurePosixPath(dest)
            names = {entry["name"].casefold() for entry in entries(target,str(target_path.parent))}
            if target_path.name.casefold() in names:
                if policy == "跳过":
                    return {"path":dest,"skipped":True}
                if policy == "保留两份":
                    for i in range(1,5002):
                        candidate = f"{target_path.stem} ({i}){target_path.suffix}"
                        if candidate.casefold() not in names:
                            dest = str(target_path.with_name(candidate))
                            break
                if policy in ("仅变化","比较差异"):
                    a = source.info(path,self.guard)
                    b = target.info(dest,self.guard)
                    if policy == "比较差异" or a["sha256"] == b["sha256"]:
                        return {"path":dest,"skipped":True,"source":a,"target":b,
                                "equal":a["sha256"] == b["sha256"]}
            elif policy == "比较差异":
                return {"path":dest,"skipped":True,"missing":True}
            overwrite = policy in ("覆盖", "仅变化")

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
                block = source.read(path, self.offset, size, self.compressed) if isinstance(source, RemoteFolder) else source.read(path, self.offset)
                if len(block) != min(CHUNK, size - self.offset):
                    raise TransferError("source_changed")
                self.guard()
                if isinstance(target, RemoteFolder) and self.compressed:
                    reply = target.append(dest, digest, size, self.offset, block, True)
                else:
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
        return {"path": dest, "size": size, "sha256": digest}


def child_path(root, relative):
    for part in relative.split("/"):
        root = child(root,part)
    return root


def walk(folder, base, guard=lambda:None):
    stack = [(base, ".")]
    count = 0
    while stack:
        path, relative = stack.pop()
        guard()
        for item in entries(folder, path):
            name = child(relative, item["name"])
            count += 1
            if count > 50000 or len(name)>512:
                raise TransferError("directory_too_large")
            if item["type"]=="directory":
                stack.append((child(path,item["name"]),name))
            yield name, item


def differences(local, remote, base, dest, limit=500):
    left = dict(walk(local,dest))
    right = dict(walk(remote,base))
    diff = []
    for name in sorted(set(left)|set(right)):
        if name not in left:
            reason = "remote_only"
        elif name not in right:
            reason = "local_only"
        elif left[name]["type"] != right[name]["type"]:
            reason = "type"
        elif left[name]["type"] == "directory":
            continue
        elif left[name]["size"] != right[name]["size"]:
            reason = "size"
        elif local.info(child_path(dest,name))["sha256"] != remote.info(child_path(base,name))["sha256"]:
            reason = "sha256"
        else:
            continue
        diff.append({"path":name,"difference":reason})
        if len(diff)>=limit:
            return {"entries":diff,"truncated":True}
    return {"entries":diff,"truncated":False}
