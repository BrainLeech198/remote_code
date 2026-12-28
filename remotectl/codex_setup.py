"""Install the local stdio entry after the user confirms a LAN target."""

import json
import os
from pathlib import Path
import re
import sys
import tempfile
import tomllib
from tkinter import messagebox

from .core import mcp_sessions

_START = "# BEGIN Remote Code managed MCP"
_END = "# END Remote Code managed MCP"


def mcp_command(profile=None):
    """Resolve the paired MCP launch command without relying on Codex's working directory."""
    target = ["--sessions"] if profile is None else ["--profile", profile]
    python = Path(sys.executable).resolve()
    if getattr(sys, "frozen", False):
        executable = python.parent.parent / "RemoteCode-MCP" / "RemoteCode-MCP.exe"
        if not executable.is_file():
            raise ValueError("找不到安装包中的 MCP 程序")
        return executable, target, None
    from importlib.util import find_spec
    if find_spec("mcp") is None:
        raise ValueError("当前 Python 环境缺少 MCP，请安装 requirements-mcp.txt")
    root = Path(__file__).resolve().parents[1]
    return python, ["-m", "remotectl", "mcp", "--lan", *target], root


def write_config(path, executable, profile, *, args=None, cwd=None):
    original = path.read_bytes() if path.exists() else b""
    text = original.decode("utf-8")
    config = tomllib.loads(text)
    pattern = re.compile(r"(?m)^" + re.escape(_START) + r"\n[\s\S]*?^" + re.escape(_END) + r"(?:\n|$)")
    normalized = text.replace("\r\n", "\n")
    matches = list(pattern.finditer(normalized))
    if len(matches) > 1:
        raise ValueError("Codex 配置包含多条 Remote Code 管理记录")
    existing = config.get("mcp_servers", {}).get("remote-code")
    if existing is not None and not matches:
        raise ValueError("Codex 已有手动配置的 remote-code，请保留或先移除该条目")
    if matches:
        section = tomllib.loads(matches[0].group())
        managed = section["mcp_servers"]["remote-code"]
        if (managed != existing or set(managed) not in ({"command", "args"}, {"command", "args", "cwd"})
                or set(section) != {"mcp_servers"}
                or set(section["mcp_servers"]) != {"remote-code"}):
            raise ValueError("Remote Code 管理条目已被修改，请检查 Codex 配置")
    args = args if args is not None else ["--profile", profile]
    block = (_START + "\n[mcp_servers.remote-code]\n"
             + f"command = {json.dumps(str(executable), ensure_ascii=False)}\n"
             + f"args = {json.dumps(args, ensure_ascii=False)}\n"
             + (f"cwd = {json.dumps(str(cwd), ensure_ascii=False)}\n" if cwd else "")
             + _END + "\n")
    updated = pattern.sub(lambda _: block, normalized) if matches else normalized.rstrip() + "\n\n" + block
    if updated == normalized:
        return
    tomllib.loads(updated)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        stream.write(updated.encode("utf-8"))
    try:
        if (path.read_bytes() if path.exists() else b"") != original:
            raise ValueError("Codex 配置刚被其它程序修改，请重试")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def connect_codex(parent, profile):
    config_dir = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    try:
        ref, record = mcp_sessions.bind(profile)
        executable, args, cwd = mcp_command()
        target = f"{record['ip']}:{record['port']} · {profile}"
        if not messagebox.askyesno("接入 Codex", f"允许 Codex 使用 {target}？\n其他已接入的有效会话仍可通过各自编号访问。",
                                   parent=parent):
            return
        write_config(config_dir / "config.toml", executable, profile, args=args, cwd=cwd)
        mcp_sessions.enroll(ref)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        messagebox.showerror("接入 Codex", str(exc), parent=parent)
    else:
        messagebox.showinfo("接入 Codex", "已接入。请调用 remote_list_sessions 确认目标。首次接入或从固定会话升级时，请重新加载 MCP 或重启 Codex。", parent=parent)
