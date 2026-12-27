"""A single locally selected text snapshot. Network calls only stage edits."""

import difflib
import os
from pathlib import Path
import secrets
import tempfile


class SharedFile:
    def __init__(self, path):
        self.path = Path(path).resolve(strict=True)
        if not self.path.is_file():
            raise ValueError()
        self.original = self._read()
        self.text = self.original.decode("utf-8-sig")
        self.version = secrets.token_hex(16)
        self.pending = None

    def _read(self):
        with self.path.open("rb") as stream:
            raw = stream.read(32769)
        if len(raw) > 32768 or b"\0" in raw:
            raise ValueError()
        return raw

    def request(self, data):
        if not data:
            return {"name": self.path.name, "version": self.version, "text": self.text}
        if set(data) != {"version", "text"} or data["version"] != self.version:
            raise ValueError()
        text = data["text"]
        if (self.pending is not None or not isinstance(text, str) or "\0" in text
                or len(text.encode("utf-8")) > 32768 or text == self.text):
            raise ValueError()
        self.pending = text
        return {"state": "pending_local_review"}

    def diff(self):
        return "\n".join(difflib.unified_diff(
            self.text.splitlines(keepends=True), self.pending.splitlines(keepends=True),
            fromfile="原文件", tofile="建议内容", lineterm=""))

    def apply(self):
        if self.pending is None:
            raise ValueError()
        encoding = "utf-8-sig" if self.original.startswith(b"\xef\xbb\xbf") else "utf-8"
        raw = self.pending.encode(encoding)
        if len(raw) > 32768:
            raise ValueError()
        with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as stream:
            tmp = Path(stream.name)
        try:
            tmp.write_bytes(raw)
            if self.path.is_symlink() or self._read() != self.original:
                raise ValueError()
            os.replace(tmp, self.path)
        finally:
            tmp.unlink(missing_ok=True)
        self.original, self.text = raw, self.pending
        self.version = secrets.token_hex(16)
        self.pending = None
