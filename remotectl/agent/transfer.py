"""Windows directory capability for binary transfer, separate from project reads."""
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import hashlib
import os
from pathlib import Path
import re
import secrets
import threading
import zlib

from . import windows_secure as win
from .project_readonly import ProjectReadOnly

CHUNK = 1024 * 1024
PREFIX = ".remotectl-part-"
DELETE = 0x10000
FILE_WRITE_DATA = 2
FILE_OPEN_IF = 3


class TransferError(ValueError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def validate_size(size):
    if type(size) is not int or not 0 <= size < 2**63:
        raise TransferError("invalid_size")


def check_hash(digest):
    if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
        raise TransferError("invalid_hash")


def compress(block):
    packed = zlib.compress(block, 1)
    return b"Z" + packed if len(packed) < len(block) else b"R" + block


def decompress(block):
    if block[:1] == b"R" and len(block) <= CHUNK+1:
        return block[1:]
    if block[:1] == b"Z":
        try:
            decoder = zlib.decompressobj()
            result = decoder.decompress(block[1:], CHUNK+1)
            if decoder.eof and not decoder.unused_data and len(result) <= CHUNK:
                return result
        except zlib.error:
            pass
    raise TransferError("invalid_chunk")


class Rename(ctypes.Structure):
    _fields_ = [("replace", wintypes.BOOLEAN), ("root", wintypes.HANDLE),
                ("length", wintypes.ULONG), ("name", wintypes.WCHAR * 256)]


def publish(handle, parent, name, overwrite):
    if type(overwrite) is not bool:
        raise TransferError("invalid_conflict")
    info = Rename(overwrite, parent, len(name.encode("utf-16-le")), name)
    iosb = win.IO_STATUS_BLOCK()
    _, native = win._api()
    rename = native.NtSetInformationFile
    rename.restype = ctypes.c_long
    rename.argtypes = [wintypes.HANDLE, ctypes.POINTER(win.IO_STATUS_BLOCK),
                       wintypes.LPVOID, wintypes.ULONG, wintypes.ULONG]
    status = rename(handle, ctypes.byref(iosb), ctypes.byref(info), ctypes.sizeof(info), 10)
    if status & 0xffffffff == 0xc0000035:
        raise TransferError("conflict")
    if status & 0x80000000:
        win._raise_status(native, status, "rename")


class Folder:
    def __init__(self, path, *, writable=False, manage=False):
        if os.name != "nt":
            raise TransferError("secure_open_unavailable")
        self.project = ProjectReadOnly(Path(path))
        self.writable = writable
        self.manage = writable and manage
        self.grant = secrets.token_hex(16)
        self.progress = None
        self.lock = threading.Lock()
        self.stopped = threading.Event()

    def retire(self):
        self.stopped.set()
        threading.Thread(target=self.close, daemon=True).start()

    def close(self):
        self.stopped.set()
        with self.lock:
            self.project.close()

    def check(self):
        if self.stopped.is_set():
            raise TransferError("cancelled")

    def parts(self, path):
        parts = self.project._windows_parts(path)
        if any(os.path.isreserved(part) or "~" in part or part.casefold().startswith(PREFIX)
               or len(part.encode("utf-16-le")) > 510 for part in parts):
            raise TransferError("invalid_path")
        return parts

    @contextmanager
    def parent(self, parts):
        with self.lock:
            self.check()
            if not parts:
                raise TransferError("invalid_path")
            root = self.project._windows_root
            chain = win.open_components(root, parts[:-1], directory=True)
            try:
                yield chain.handle if chain else root
            finally:
                if chain:
                    chain.close()

    @contextmanager
    def stream(self, path, digest=None):
        import msvcrt
        parts = self.parts(path)
        write = digest is not None
        name = parts[-1] if parts else ""
        if write:
            if not self.writable:
                raise TransferError("unauthorized")
            check_hash(digest)
            name = PREFIX + hashlib.sha256((name + digest).encode()).hexdigest()
        with self.parent(parts) as parent:
            handle = win._open_relative(parent, name, False, share=0 if write else 1,
                                        access_extra=FILE_WRITE_DATA | DELETE if write else 0,
                                        disposition=FILE_OPEN_IF if write else win.FILE_OPEN)
            try:
                info = win._standard_info(win._api()[0], handle)
                if info.NumberOfLinks != 1:
                    raise TransferError("out_of_scope")
                fd = msvcrt.open_osfhandle(handle.value, os.O_BINARY | (os.O_RDWR if write else os.O_RDONLY))
            except BaseException:
                win.close(handle)
                raise
            with os.fdopen(fd, "r+b" if write else "rb", buffering=0) as file:
                yield file, parent, handle, parts[-1]

    def listing(self, path, offset=0):
        parts = self.parts(path)
        if type(offset) is not int or not 0 <= offset <= 5000:
            raise TransferError("invalid_offset")
        with self.lock:
            self.check()
            root = self.project._windows_root
            chain = win.open_components(root, parts, directory=True)
            try:
                items = win.list_directory(chain.handle if chain else root, timestamps=True)
            finally:
                if chain:
                    chain.close()
        entries = []
        for name, kind, size, modified in items:
            try:
                self.parts(name)
            except ValueError:
                continue
            if kind in ("file", "directory"):
                entries.append(dict(name=name,type=kind,size=size,modified_ns=modified))
        entries.sort(key=lambda e:(e["type"]!="directory",e["name"].casefold()))
        return {"path":path, "entries":entries[offset:offset+100],
                "next_offset":offset+100 if offset+100 < len(entries) else None}

    def manage_entry(self, path, directory, new_name=None):
        if not self.manage or type(directory) is not bool:
            raise TransferError("unauthorized")
        parts = self.parts(path)
        if new_name is not None and len(self.parts(new_name)) != 1:
            raise TransferError("invalid_path")
        with self.parent(parts) as parent:
            handle = win._open_relative(parent, parts[-1], directory, share=0, access_extra=DELETE)
            try:
                kernel,_ = win._api()
                if not directory and win._standard_info(kernel,handle).NumberOfLinks != 1:
                    raise TransferError("out_of_scope")
                self.check()
                if new_name is not None:
                    publish(handle,parent,new_name,False)
                else:
                    # FileDispositionInfo removes only this open object, never a tree.
                    flag = wintypes.BOOL(True)
                    fn = kernel.SetFileInformationByHandle
                    fn.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
                    if not fn(handle,4,ctypes.byref(flag),ctypes.sizeof(flag)):
                        raise ctypes.WinError(ctypes.get_last_error())
            finally:
                win.close(handle)
        return {"path":path,"name":new_name}

    def mkdir(self, path):
        if not self.writable:
            raise TransferError("unauthorized")
        parts = self.parts(path)
        with self.parent(parts) as parent:
            win.close(win._open_relative(parent, parts[-1], True, disposition=FILE_OPEN_IF))
        return {"path": path}

    def digest(self, file, guard):
        result = hashlib.sha256()
        file.seek(0)
        while True:
            self.check()
            guard()
            block = file.read(CHUNK)
            if not block:
                return result.hexdigest()
            result.update(block)

    def info(self, path, guard=lambda: None):
        with self.stream(path) as (file, *_):
            stat = os.fstat(file.fileno())
            return {"size": stat.st_size, "modified_ns": stat.st_mtime_ns,
                    "sha256": self.digest(file, guard)}

    def read(self, path, offset):
        validate_size(offset)
        with self.stream(path) as (file, *_):
            file.seek(offset)
            return file.read(CHUNK)

    def resume(self, path, digest, size, reset=False):
        validate_size(size)
        with self.stream(path, digest) as (file, *_):
            if reset:
                file.truncate(0)
            offset = file.seek(0, os.SEEK_END)
            if offset > size:
                raise TransferError("invalid_offset")
            return {"offset": offset}

    def append(self, path, digest, size, offset, block):
        validate_size(size)
        validate_size(offset)
        if not isinstance(block, bytes) or not 0 < len(block) <= CHUNK or offset + len(block) > size:
            raise TransferError("invalid_chunk")
        with self.stream(path, digest) as (file, *_):
            if file.seek(0, os.SEEK_END) != offset:
                raise TransferError("invalid_offset")
            if file.write(block) != len(block):
                raise TransferError("short_write")
            return {"offset": file.tell()}

    def commit(self, path, digest, size, overwrite=False, guard=lambda: None):
        validate_size(size)
        with self.stream(path, digest) as (file, parent, handle, name):
            if file.seek(0, os.SEEK_END) != size or self.digest(file, guard) != digest:
                raise TransferError("checksum_mismatch")
            os.fsync(file.fileno())
            self.check()
            guard()
            publish(handle, parent, name, overwrite)
        return {"path": path, "size": size, "sha256": digest}


def dispatch(folder, data, block, guard):
    guard()
    action = data["action"]
    path = data["path"]
    if block and action != "append":
        raise TransferError("bad_request")
    if action == "open":
        return {"grant": folder.grant, "writable": folder.writable, "manage": folder.manage, "compression": True}
    if data.get("grant") != folder.grant:
        raise TransferError("grant_changed")
    if action == "info":
        return folder.info(path, guard)
    if action == "list":
        return folder.listing(path, data.get("offset", 0))
    if action == "rename":
        if not isinstance(data.get("new_name"), str):
            raise TransferError("invalid_path")
        return folder.manage_entry(path, data["directory"], data["new_name"])
    if action == "delete":
        return folder.manage_entry(path, data["directory"])
    if action == "mkdir":
        return folder.mkdir(path)
    if action == "read":
        chunk = folder.read(path, data["offset"])
        folder.progress = ("下载", path, data["offset"] + len(chunk), data.get("size"))
        return compress(chunk) if data.get("compressed") is True else chunk
    if action == "resume":
        return folder.resume(path, data["sha256"], data["size"], data.get("reset") is True)
    if action == "append":
        if data.get("compressed") is True:
            block = decompress(block)
        result = folder.append(path, data["sha256"], data["size"], data["offset"], block)
        folder.progress = ("上传", path, result["offset"], data["size"])
        return result
    if action == "commit":
        return folder.commit(path, data["sha256"], data["size"], data.get("overwrite", False), guard)
    raise TransferError("bad_request")
