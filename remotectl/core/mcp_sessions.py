"""Explicitly enrolled LAN sessions for the dynamic stdio entry.

Each reference pins the exact DPAPI blob confirmed locally. Replacing even a
same-name record invalidates older references without retargeting a call.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import time

from . import lan


def directory():
    return Path.home() / ".remotectl" / "mcp-sessions"


class BoundSession(str):
    def __new__(cls, profile, session_id):
        value = super().__new__(cls, profile)
        value.session_id = session_id
        return value


def bind(profile):
    encrypted = lan.record_path(profile).read_bytes()
    ref = BoundSession(profile, hashlib.sha256(encrypted).hexdigest())
    return ref, lan.load_record(ref)


def enroll(ref):
    record = lan.load_record(ref)
    root = directory()
    root.mkdir(parents=True, exist_ok=True)
    entry = {"profile": str(ref), "session_id": ref.session_id, "selected": time.time(),
             "expires": record["expires"], "ip": record["ip"], "port": record["port"],
             "fingerprint": lan.fingerprint(base64.b64decode(record["der"], validate=True))}
    raw = lan.protect(json.dumps(entry).encode())
    with tempfile.NamedTemporaryFile(dir=root, delete=False) as stream:
        temp = Path(stream.name)
        stream.write(raw)
    try:
        os.replace(temp, root / (ref.session_id + ".ref"))
    finally:
        temp.unlink(missing_ok=True)


def reference(ident):
    if not isinstance(ident, str) or not re.fullmatch("[0-9a-f]{64}", ident):
        raise ValueError("无效的会话编号")
    path = directory() / (ident + ".ref")
    entry = json.loads(lan.protect(path.read_bytes(), decrypt=True))
    if entry["session_id"] != ident:
        raise ValueError("会话编号不匹配")
    return entry


def resolve(ident):
    entry = reference(ident)
    ref = BoundSession(entry["profile"], ident)
    return ref, lan.load_record(ref)


def catalog():
    items = []
    latest = None
    for path in directory().glob("*.ref"):
        try:
            entry = reference(path.stem)
            latest = max(latest or 0, entry["selected"])
            if entry["expires"] <= time.time():
                continue
            ref = BoundSession(entry.pop("profile"), path.stem)
            lan.load_record(ref)
            items.append(entry)
        except (OSError, TypeError, ValueError, KeyError):
            continue
    items.sort(key=lambda entry: entry["selected"], reverse=True)
    for entry in items:
        entry["selected"] = entry["selected"] == latest
        entry["online"] = None
    return items


def folder_access(ref, folder=None, remote_grant=None):
    """Grant a specific local directory to one enrolled MCP session, or revoke it."""
    root = directory()
    path = root / (ref.session_id + ".folder")
    if folder is None:
        path.unlink(missing_ok=True)
        return
    resolve(ref.session_id)
    stat = folder.project.root.stat()
    import psutil
    entry = {"session_id": ref.session_id, "root": str(folder.project.root),
             "pid": os.getpid(), "created": psutil.Process().create_time(), "remote": remote_grant,
             "identity": [stat.st_dev, stat.st_ino], "grant": folder.grant}
    blob = lan.protect(json.dumps(entry).encode())
    with tempfile.NamedTemporaryFile(dir=root, delete=False) as stream:
        temp = Path(stream.name)
        stream.write(blob)
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def local_folder(ref):
    path = directory() / (ref.session_id + ".folder")
    entry = json.loads(lan.protect(path.read_bytes(), decrypt=True))
    import psutil
    try:
        if psutil.Process(entry["pid"]).create_time() != entry["created"]:
            raise ValueError("授权进程已变化")
    except psutil.Error:
        raise ValueError("授权进程已退出") from None
    if entry["session_id"] != ref.session_id:
        raise ValueError("授权不匹配")
    return entry
