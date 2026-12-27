"""Run one explicit project task chosen by the local Windows operator."""

import base64
from dataclasses import dataclass
import ctypes
import os
from pathlib import Path
import subprocess
import tempfile

from .command_check import CHECKS

TIMEOUT = 20
OUTPUT_LIMIT = 4096


@dataclass(frozen=True)
class ProjectTask:
    name: str
    directory: Path
    shell: str
    command: str

    def run(self):
        root = os.environ.get("SystemRoot")
        if not root or not self.directory.is_dir():
            return {"state": "unavailable"}
        _, relative = CHECKS[self.shell][0]
        executable = Path(root) / relative
        if not executable.is_file():
            return {"state": "unavailable"}
        if self.shell == "powershell":
            encoded = base64.b64encode(self.command.encode("utf-16-le")).decode("ascii")
            arguments = [str(executable), "-NoLogo", "-NoProfile", "-NonInteractive",
                         "-EncodedCommand", encoded]
        else:
            arguments = f'"{executable}" /d /s /c "{self.command}"'
        allowed = {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH", "PATHEXT",
                   "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMFILES", "PROGRAMDATA"}
        environment = {key: value for key, value in os.environ.items() if key.upper() in allowed}
        codepage = ctypes.windll.kernel32.GetOEMCP()

        def read(stream):
            stream.seek(0)
            raw = stream.read(OUTPUT_LIMIT + 1)
            return raw[:OUTPUT_LIMIT].decode(f"cp{codepage}", errors="replace"), len(raw) > OUTPUT_LIMIT

        try:
            with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
                try:
                    completed = subprocess.run(
                        arguments, executable=str(executable), cwd=self.directory, env=environment,
                        stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                        creationflags=subprocess.CREATE_NO_WINDOW, timeout=TIMEOUT,
                    )
                    state, code = "finished", completed.returncode
                except subprocess.TimeoutExpired:
                    state, code = "timeout", None
                out, out_truncated = read(stdout)
                err, err_truncated = read(stderr)
        except OSError:
            return {"state": "unavailable"}
        return {"state": state, "exit_code": code, "stdout": out, "stderr": err,
                "truncated": out_truncated or err_truncated}
