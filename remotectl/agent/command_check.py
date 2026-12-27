"""Fixed, read-only shell checks for a locally approved LAN session."""

import os
from pathlib import Path
import subprocess

CHECKS = {
    "cmd": (("SystemRoot", "System32/cmd.exe"), ("/d", "/c", "ver")),
    "powershell": (("SystemRoot", "System32/WindowsPowerShell/v1.0/powershell.exe"),
                   ("-NoLogo", "-NoProfile", "-NonInteractive", "-Command",
                    "$PSVersionTable.PSVersion.ToString()")),
    "bash": (("ProgramFiles", "Git/bin/bash.exe"),
             ("--noprofile", "--norc", "-c", 'printf "%s\\n" "$BASH_VERSION"')),
}


def run_check(shell):
    (root, relative), arguments = CHECKS[shell]
    base = os.environ.get(root)
    if not base:
        return {"state": "unavailable"}
    executable = Path(base) / relative
    if not executable.is_file():
        return {"state": "unavailable"}
    environment = {key: value for key, value in os.environ.items()
                   if key.upper() in {"SYSTEMROOT", "WINDIR", "TEMP", "TMP"}}
    try:
        completed = subprocess.run(
            [str(executable), *arguments], cwd=str(executable.parent), env=environment,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=3,
        )
    except subprocess.TimeoutExpired:
        return {"state": "timeout"}
    except OSError:
        return {"state": "unavailable"}
    return {"state": "finished", "exit_code": completed.returncode,
            "stdout": completed.stdout[:2048].decode("ascii", errors="replace").strip(),
            "stderr": completed.stderr[:2048].decode("ascii", errors="replace").strip()}
