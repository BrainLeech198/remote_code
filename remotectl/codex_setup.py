"""Install the local stdio entry after the user confirms a LAN target."""

import json
import os
from pathlib import Path
import re
import sys
import tempfile
import tomllib
from tkinter import messagebox

from .core.lan import load_record

_START = "# BEGIN Remote Code managed MCP"
_END = "# END Remote Code managed MCP"


def write_config(path, executable, profile):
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
        managed = tomllib.loads(matches[0].group())["mcp_servers"]["remote-code"]
        if managed != existing or set(managed) != {"command", "args"}:
            raise ValueError("Remote Code 管理条目已被修改，请检查 Codex 配置")
    block = (_START + "\n[mcp_servers.remote-code]\n"
             + f"command = {json.dumps(str(executable), ensure_ascii=False)}\n"
             + f"args = {json.dumps(['--profile', profile], ensure_ascii=False)}\n"
             + _END + "\n")
    updated = pattern.sub(lambda _: block, normalized) if matches else normalized.rstrip() + "\n\n" + block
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
    executable = Path(sys.executable).resolve().parent.parent / "RemoteCode-MCP" / "RemoteCode-MCP.exe"
    config_dir = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    try:
        load_record(profile)
        if not executable.is_file():
            raise ValueError("找不到安装包中的 MCP 程序")
        if not messagebox.askyesno("接入 Codex", "将这个已配对的目标设为 Codex 的 Remote Code 连接？",
                                   parent=parent):
            return
        write_config(config_dir / "config.toml", executable, profile)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        messagebox.showerror("接入 Codex", str(exc), parent=parent)
    else:
        messagebox.showinfo("接入 Codex", "配置已保存。重新打开 Codex 后即可使用 Remote Code。", parent=parent)
