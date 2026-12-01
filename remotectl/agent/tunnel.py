"""Cloudflare Quick Tunnel 管理。

cloudflared.exe 按需下载到用户目录，不写入项目仓库。
Quick Tunnel 无需账号，但 URL 每次启动都会变化。
"""

import os
import re
import subprocess
import urllib.request

from ..core import session

CF_URL = (
    "https://github.com/cloudflare/cloudflared/releases/latest/download/"
    "cloudflared-windows-amd64.exe"
)
URL_RE = re.compile(r"https://[A-Za-z0-9.-]+\.trycloudflare\.com")


def cloudflared_path():
    session.ensure_config_dir()
    os.makedirs(session.BIN_DIR, exist_ok=True)
    return os.path.join(session.BIN_DIR, "cloudflared.exe")


def ensure_cloudflared():
    path = cloudflared_path()
    if os.path.exists(path) and os.path.getsize(path) > 1_000_000:
        return path
    print("[tunnel] downloading cloudflared.exe ...", flush=True)
    partial = path + ".part"
    urllib.request.urlretrieve(CF_URL, partial)
    os.replace(partial, path)
    print("[tunnel] cloudflared.exe ready", flush=True)
    return path


def find_url(line):
    match = URL_RE.search(line or "")
    return match.group(0) if match else None


def start_tunnel(port):
    """启动隧道进程，返回 (process, url_holder)。"""
    binary = ensure_cloudflared()
    process = subprocess.Popen(
        [binary, "tunnel", "--url", "http://127.0.0.1:%d" % port,
         "--no-autoupdate", "--protocol", "http2"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace",
    )
    holder = {"url": None}

    def pump():
        assert process.stdout is not None
        for line in process.stdout:
            line = line.rstrip()
            if holder["url"] is None:
                url = find_url(line)
                if url:
                    holder["url"] = url
            if re.search(r"(?i)err|fail|error", line):
                print("[cf] " + line, flush=True)

    import threading
    threading.Thread(target=pump, daemon=True).start()
    return process, holder


def stop_tunnel(process):
    if process and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
