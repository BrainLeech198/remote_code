"""Bounded read-only access to one locally approved project directory."""

from datetime import datetime, timezone
import os
from pathlib import Path, PureWindowsPath
import threading

MAX_PAGE_SIZE = 100
MAX_FILE_BYTES = 32 * 1024
MAX_AUDIT_ITEMS = 100


class ProjectReadError(ValueError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code
EXCLUDED_NAMES = frozenset({
    ".git", ".venv", "venv", "node_modules", "__pycache__", ".ssh", ".aws",
    "secrets", "credentials", ".npmrc", ".pypirc", ".netrc", ".git-credentials",
    "id_rsa", "id_ed25519",
})


def _excluded(name):
    lower = name.casefold()
    return (lower in EXCLUDED_NAMES or lower == ".env" or lower.startswith(".env.")
            or lower.startswith(("credential", "secret"))
            or lower.endswith((".pem", ".key", ".p12", ".pfx", ".secret")))


def _audit_target(value):
    return value if isinstance(value, str) and len(value) <= 512 else "."


def _is_reparse(path):
    try:
        stat = path.lstat()
    except OSError as exc:
        raise ValueError("path_unavailable") from exc
    if path.is_symlink() or getattr(stat, "st_file_attributes", 0) & 0x400:
        raise ValueError("reparse_point")
    return stat


class ProjectReadOnly:
    def __init__(self, directory):
        root = Path(directory)
        _is_reparse(root)
        self.root = root.resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError("project_root_invalid")
        self._windows_root = None
        if os.name == "nt":
            from . import windows_secure
            self._windows_root = windows_secure.open_root(self.root)
        self.lock = threading.RLock()
        self.paused = False
        self.events = []
        self.diagnostic_app = None

    def _record(self, action, target, result):
        self.events.append({
            "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "action": action,
            "target": target,
            "result": result,
        })
        del self.events[:-MAX_AUDIT_ITEMS]

    def _path(self, relative, *, directory=None):
        self._validate_root()
        if (not isinstance(relative, str) or not relative or len(relative) > 512
                or "\x00" in relative or "\\" in relative):
            raise ValueError("path_invalid")
        windows = PureWindowsPath(relative)
        candidate = Path(relative)
        if windows.is_absolute() or windows.drive or candidate.is_absolute():
            raise ValueError("path_outside_project")
        parts = relative.split("/")
        # Win32 normalizes trailing dots/spaces and interprets colons as ADS.
        # Reject these spellings before any filesystem lookup on every host.
        if any(":" in part or part.endswith((".", " ")) for part in parts):
            raise ProjectReadError("invalid_path")
        if any(part in ("", ".", "..") or _excluded(part) for part in parts):
            raise ProjectReadError("out_of_scope" if part == ".." else "invalid_path")
        current = self.root
        for part in parts:
            current = current / part
            _is_reparse(current)
        resolved = current.resolve(strict=True)
        if not resolved.is_relative_to(self.root):
            raise ValueError("path_outside_project")
        if directory is True and not resolved.is_dir():
            raise ValueError("directory_required")
        if directory is False and not resolved.is_file():
            raise ValueError("file_required")
        return resolved

    def _validate_root(self):
        if os.name == "nt":
            from . import windows_secure
            windows_secure.validate_root(self._windows_root)
            return
        _is_reparse(self.root)
        if self.root.resolve(strict=True) != self.root or not self.root.is_dir():
            raise ValueError("project_root_changed")

    def info(self):
        with self.lock:
            self._record("info", ".", "ok")
            return {"project": self.root.name, "paused": self.paused,
                    "application": self.diagnostic_app[0] if self.diagnostic_app else None,
                    "excluded_defaults": sorted(EXCLUDED_NAMES),
                    "excluded_patterns": [".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "*.secret"]}

    def app_status(self):
        with self.lock:
            if self.paused or self.diagnostic_app is None:
                self._record("app_status", ".", "denied")
                raise ValueError("app_not_authorized")
            name, port = self.diagnostic_app
            from .app_status import probe
            state = probe(port)
            self._record("app_status", name, state)
            return {"name": name, "state": state}

    def list(self, relative, offset, limit):
        if type(offset) is not int or not 0 <= offset <= 100000:
            raise ValueError("offset_invalid")
        if type(limit) is not int or not 1 <= limit <= MAX_PAGE_SIZE:
            raise ValueError("limit_invalid")
        with self.lock:
            if self.paused:
                self._record("list", _audit_target(relative), "denied")
                raise ProjectReadError("paused")
            try:
                if os.name == "nt":
                    result = self._windows_list(relative, offset, limit)
                    self._record("list", relative, "ok")
                    return result
                self._validate_root()
                path = self.root if relative == "." else self._path(relative, directory=True)
                directory_stat = path.stat()
                entries = []
                for index, item in enumerate(path.iterdir()):
                    if index >= 5000:
                        raise ValueError("directory_too_large")
                    if _excluded(item.name):
                        continue
                    try:
                        stat = _is_reparse(item)
                    except ValueError:
                        entries.append((item.name, "unavailable", None))
                        continue
                    kind = "directory" if item.is_dir() else ("file" if item.is_file() else "other")
                    entries.append((item.name, kind, stat.st_size if kind == "file" else None))
                if path.resolve(strict=True) != path or path.stat().st_ino != directory_stat.st_ino:
                    raise ValueError("directory_changed")
                entries.sort(key=lambda row: (row[1] != "directory", row[0].casefold()))
                page = entries[offset:offset + limit]
                result = {"path": relative, "entries": [
                    {"name": name, "type": kind, **({"size": size} if size is not None else {})}
                    for name, kind, size in page
                ], "next_offset": offset + len(page) if offset + len(page) < len(entries) else None}
            except (ValueError, OSError):
                self._record("list", _audit_target(relative), "denied")
                raise
            self._record("list", relative, "ok")
            return result

    def read(self, relative, tail_bytes):
        if type(tail_bytes) is not int or not 1 <= tail_bytes <= MAX_FILE_BYTES:
            raise ValueError("size_invalid")
        with self.lock:
            if self.paused:
                self._record("read", _audit_target(relative), "denied")
                raise ProjectReadError("paused")
            try:
                if os.name == "nt":
                    result = self._windows_read(relative, tail_bytes)
                    self._record("read", relative, "ok")
                    return result
                path = self._path(relative, directory=False)
                stat = path.stat()
                with path.open("rb") as stream:
                    opened = os.fstat(stream.fileno())
                    if (opened.st_dev, opened.st_ino) != (stat.st_dev, stat.st_ino):
                        raise ValueError("file_changed")
                    stream.seek(max(0, stat.st_size - tail_bytes))
                    data = stream.read(tail_bytes + 1)
                if _is_reparse(path).st_ino != stat.st_ino:
                    raise ValueError("file_changed")
                if self._path(relative, directory=False) != path:
                    raise ValueError("file_changed")
                truncated = stat.st_size > tail_bytes or len(data) > tail_bytes
                data = data[-tail_bytes:]
                if b"\x00" in data:
                    raise ValueError("binary_file")
                try:
                    text = data.decode("utf-8")
                except UnicodeDecodeError as exc:
                    if exc.start > 3:
                        raise ValueError("not_utf8_text") from exc
                    for trim in range(1, min(4, len(data))):
                        try:
                            text = data[trim:].decode("utf-8")
                            break
                        except UnicodeDecodeError:
                            continue
                    else:
                        raise ValueError("not_utf8_text") from exc
                result = {"path": relative, "text": text, "truncated": truncated}
            except (ValueError, OSError, UnicodeDecodeError):
                self._record("read", _audit_target(relative), "denied")
                raise
            self._record("read", relative, "ok")
            return result

    def audit(self):
        with self.lock:
            return list(self.events[-20:])

    def _windows_parts(self, relative):
        if not isinstance(relative, str) or not relative or len(relative) > 512 or "\\" in relative:
            raise ProjectReadError("invalid_path")
        if relative == ".":
            return []
        windows = PureWindowsPath(relative)
        if windows.is_absolute() or windows.drive:
            raise ProjectReadError("out_of_scope")
        parts = relative.split("/")
        if any(not part or part in (".", "..") for part in parts):
            raise ProjectReadError("out_of_scope" if ".." in parts else "invalid_path")
        if any(":" in part or part.endswith((".", " ")) for part in parts):
            raise ProjectReadError("invalid_path")
        if any(_excluded(part) for part in parts):
            raise ProjectReadError("out_of_scope")
        return parts

    def _windows_list(self, relative, offset, limit):
        from . import windows_secure
        parts = self._windows_parts(relative)
        chain = windows_secure.open_components(self._windows_root, parts, directory=True)
        handle = self._windows_root if chain is None else chain.handle
        try:
            entries = [row for row in windows_secure.list_directory(handle)
                       if not _excluded(row[0])]
            entries.sort(key=lambda row: (row[1] != "directory", row[0].casefold()))
            page = entries[offset:offset + limit]
            return {"path": relative, "entries": [
                {"name": name, "type": kind, **({"size": size} if size is not None else {})}
                for name, kind, size in page
            ], "next_offset": offset + len(page) if offset + len(page) < len(entries) else None}
        finally:
            if chain is not None:
                chain.close()

    def _windows_read(self, relative, tail_bytes):
        from . import windows_secure
        parts = self._windows_parts(relative)
        if not parts:
            raise ProjectReadError("invalid_path")
        chain = windows_secure.open_components(self._windows_root, parts, directory=False)
        try:
            data, truncated = windows_secure.read_tail(chain.handle, tail_bytes)
        finally:
            chain.close()
        if b"\x00" in data:
            raise ProjectReadError("binary_file")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ProjectReadError("not_utf8_text") from exc
        return {"path": relative, "text": text, "truncated": truncated}

    def set_paused(self, value):
        if type(value) is not bool:
            raise ValueError("pause_invalid")
        with self.lock:
            self.paused = value
            self._record("pause" if value else "resume", ".", "ok")
            return self.paused

    def close(self):
        with self.lock:
            if self._windows_root is not None:
                from . import windows_secure
                windows_secure.close(self._windows_root)
                self._windows_root = None

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass
