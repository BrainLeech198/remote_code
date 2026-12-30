"""Check GitHub releases and stage verified Windows installer updates."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import urllib.request
import urllib.error
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

GITHUB_REPOSITORY = "BrainLeech198/remote_code"
from . import __version__


RELEASE_PAGE = f"https://github.com/{GITHUB_REPOSITORY}/releases/latest"
UNINSTALL_KEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\BrainLeech198.RemoteCode_is1"


class HTTPSRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme != "https":
            raise ValueError("更新服务器返回了非 HTTPS 下载地址")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_github(url: str, timeout: int):
    request = urllib.request.Request(
        url,
        headers={"Accept": "application/vnd.github+json", "User-Agent": "RemoteCode-Updater"},
    )
    return urllib.request.build_opener(HTTPSRedirectHandler()).open(request, timeout=timeout)


def latest_release() -> tuple[str, dict] | None:
    url = f"https://api.github.com/repos/{GITHUB_REPOSITORY}/releases/latest"
    try:
        with open_github(url, timeout=5) as response:
            release = json.load(response)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    tag = release.get("tag_name") if isinstance(release, dict) else None
    if not isinstance(release, dict) or release.get("draft") or release.get("prerelease") or not isinstance(tag, str) or not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag):
        raise ValueError("无法识别新版的版本号")
    version = tag[1:]
    if tuple(map(int, version.split("."))) <= tuple(map(int, __version__.split("."))):
        return None
    return version, release


def windows_install_dir() -> Path | None:
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return None

    import winreg

    try:
        access = winreg.KEY_READ | winreg.KEY_WOW64_64KEY
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, UNINSTALL_KEY, 0, access) as key:
            location, _ = winreg.QueryValueEx(key, "InstallLocation")
        if isinstance(location, str) and Path(location).is_absolute():
            directory = Path(location).resolve()
            if Path(sys.executable).resolve() == directory / "RemoteCtl" / "RemoteCtl.exe":
                return directory
    except (OSError, ValueError):
        pass
    return None


@dataclass(frozen=True)
class DownloadedUpdate:
    installer: Path
    sha256: str

    def discard(self) -> None:
        with suppress(OSError):
            self.installer.unlink(missing_ok=True)
            self.installer.parent.rmdir()


def download_windows_update(
    version: str,
    release: dict,
    install_dir: Path,
    cancelled: threading.Event,
    on_progress: Callable[[int], None],
) -> DownloadedUpdate:
    name = f"Remote-Code-Setup-{version}.exe"
    url = f"https://github.com/{GITHUB_REPOSITORY}/releases/download/v{version}/{name}"
    assets = release.get("assets")
    if not isinstance(assets, list):
        raise ValueError("发布中没有 Windows 安装包")
    asset = next((item for item in assets if isinstance(item, dict) and item.get("name") == name), {})
    digest = asset.get("digest")
    size = asset.get("size")
    if (
        asset.get("state") != "uploaded"
        or asset.get("browser_download_url") != url
        or type(size) is not int or size <= 0
        or not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-fA-F]{64}", digest)
    ):
        raise ValueError("发布中没有可校验的 Windows 安装包")

    temp_root = Path(tempfile.gettempdir()).resolve()
    if temp_root.is_relative_to(install_dir):
        raise ValueError("Windows 临时目录位于应用安装目录内")
    directory = Path(tempfile.mkdtemp(prefix="RemoteCode-update-", dir=temp_root))
    update = DownloadedUpdate(directory / name, digest.removeprefix("sha256:").lower())
    try:
        received = 0
        last_progress = -1
        checksum = hashlib.sha256()
        with open_github(url, timeout=10) as response, update.installer.open("xb") as target:
            while not cancelled.is_set():
                chunk = response.read1(256 * 1024)
                if not chunk:
                    break
                received += len(chunk)
                if received > size:
                    raise ValueError("安装包大小与发布记录不符")
                target.write(chunk)
                checksum.update(chunk)
                progress = min(99, received * 100 // size)
                if progress != last_progress:
                    on_progress(progress)
                    last_progress = progress
        if cancelled.is_set():
            raise InterruptedError("更新下载已取消")
        if received != size or checksum.hexdigest() != update.sha256:
            raise ValueError("安装包校验失败")
        return update
    except Exception:
        update.discard()
        raise


def launch_windows_update(update: DownloadedUpdate) -> None:
    """Start the detached installer runner outside the application directory."""
    import ctypes

    directory = windows_install_dir()
    if directory is None:
        raise ValueError("无法确认 Remote Code 安装目录")
    script = Path(__file__).with_name("install_update.ps1").read_text(encoding="utf-8")
    command = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    env = os.environ | {
        "REMOTE_CODE_UPDATE_INSTALLER": str(update.installer),
        "REMOTE_CODE_UPDATE_SHA256": update.sha256,
        "REMOTE_CODE_UPDATE_DIR": str(directory),
        # One-directory build: never wait on the parent shell.
        "REMOTE_CODE_UPDATE_PIDS": str(os.getpid()),
    }
    set_dll_directory = ctypes.windll.kernel32.SetDllDirectoryW
    set_dll_directory.argtypes = (ctypes.c_wchar_p,)
    set_dll_directory(None)
    try:
        subprocess.Popen(
            [str(powershell), "-NoProfile", "-NonInteractive", "-EncodedCommand", command],
            cwd=update.installer.parent.parent,
            env=env,
            creationflags=subprocess.CREATE_NO_WINDOW,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    finally:
        set_dll_directory(getattr(sys, "_MEIPASS", None))
