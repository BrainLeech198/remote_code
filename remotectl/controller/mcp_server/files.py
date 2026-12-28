"""MCP file operations return metadata only. The desktop grants each side separately."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import secrets
import threading

from mcp import types

from ...agent.transfer import Folder, TransferError
from ...core import mcp_sessions
from ..transfer import Copy, RemoteFolder

PATH = {"type": "string", "minLength": 1, "maxLength": 512}
TRANSFER = {"type": "string", "pattern": "^[0-9a-f]{24}$"}
COPY = {"path": PATH, "destination": PATH, "overwrite": {"type": "boolean"}}
OPERATIONS = {
    "remote_list_directory": ("分页浏览已授权的远程传输目录，根目录填点号。", {"path": PATH, "offset": {"type": "integer", "minimum": 0}}, ["path"]),
    "remote_file_info": ("返回远程文件大小、修改时间和 SHA-256。", {"path": PATH}, ["path"]),
    "remote_file_hash": ("查询远程文件 SHA-256。", {"path": PATH}, ["path"]),
    "remote_compare_files": ("比较远程 path 和本地 destination 的大小和哈希。", {"path": PATH, "destination": PATH}, ["path", "destination"]),
    "remote_download_file": ("下载远程 path 到本地授权目录中的 destination，默认不覆盖。", COPY, ["path", "destination"]),
    "remote_upload_file": ("上传本地 path 到远程授权目录中的 destination，默认不覆盖。", COPY, ["path", "destination"]),
    "remote_transfer_status": ("查询本会话的传输进度和校验结果。", {"transfer_id": TRANSFER}, ["transfer_id"]),
    "remote_cancel_transfer": ("取消传输并保留可续传的部分文件。", {"transfer_id": TRANSFER}, ["transfer_id"]),
}
POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="mcp-transfer")
LOCK = threading.Lock()
JOBS = OrderedDict()


def definitions():
    return [types.Tool(name=name, description=description,
                       inputSchema={"type": "object", "properties": properties,
                                    "required": required, "additionalProperties": False})
            for name, (description, properties, required) in OPERATIONS.items()]


class EnrolledCopy(Copy):
    def __init__(self, ref, grant):
        super().__init__()
        self.ref = ref
        self.grant = grant

    def guard(self):
        super().guard()
        if mcp_sessions.local_folder(self.ref)["grant"] != self.grant:
            raise TransferError("grant_changed")


def open_local(ref, remote):
    try:
        entry = mcp_sessions.local_folder(ref)
        if entry["remote"] != remote.grant:
            raise TransferError("grant_changed")
        root = Path(entry["root"])
        folder = Folder(root, writable=True)
        try:
            stat = folder.project.root.stat()
            if [stat.st_dev, stat.st_ino] != entry["identity"] or folder.project.root != root:
                raise TransferError("grant_changed")
        except BaseException:
            folder.close()
            raise
        return folder, entry["grant"]
    except (OSError, ValueError, KeyError):
        raise TransferError("unauthorized") from None


def start(job, local, remote, download, args):
    try:
        a, b = (remote, local) if download else (local, remote)
        job.run(a, b, args["path"], args["destination"], overwrite=args.get("overwrite", False))
    finally:
        local.close()


def call(ref, name, args):
    _, properties, required = OPERATIONS[name]
    if not set(required) <= set(args) <= set(properties):
        raise TransferError("bad_request")
    for key in ("path", "destination", "transfer_id"):
        if key in args and (not isinstance(args[key], str) or not 1 <= len(args[key]) <= 512):
            raise TransferError("bad_request")
    if type(args.get("overwrite", False)) is not bool:
        raise TransferError("bad_request")
    if "transfer_id" in args:
        ident = args["transfer_id"]
        with LOCK:
            job = JOBS.get((ref.session_id, ident))
        if not job:
            raise TransferError("not_found")
        if name == "remote_cancel_transfer":
            job.cancelled.set()
        return {"transfer_id": ident, "state": job.status, "bytes": job.offset, "size": job.size,
                "bytes_per_second": job.speed, "result": job.result, "error_code": job.error}
    remote = RemoteFolder(ref)
    path = args["path"]
    if name == "remote_list_directory":
        return remote.listing(path, args.get("offset", 0))
    if name in ("remote_file_info", "remote_file_hash"):
        return remote.info(path)
    local, grant = open_local(ref, remote)
    submitted = False
    try:
        local.parts(args["destination"] if name == "remote_download_file" else path)
        if name == "remote_compare_files":
            left, right = local.info(args["destination"]), remote.info(path)
            return {"local": left, "remote": right, "equal": left["sha256"] == right["sha256"]}
        job = EnrolledCopy(ref, grant)
        ident = secrets.token_hex(12)
        with LOCK:
            if len(JOBS) >= 128:
                for key, previous in list(JOBS.items()):
                    if previous.error or previous.result:
                        del JOBS[key]
                        break
                else:
                    raise TransferError("busy")
            POOL.submit(start, job, local, remote, name == "remote_download_file", args)
            submitted = True
            JOBS[ref.session_id, ident] = job
        return {"transfer_id": ident, "state": job.status}
    finally:
        if not submitted:
            local.close()
