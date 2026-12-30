"""Smoke-test the two frozen programs and verify the release artifacts."""
import asyncio
from pathlib import Path
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import zipfile

import pefile
import win32gui
import win32process
from mcp import Client, StdioServerParameters


def desktop(exe, env):
    startup = subprocess.STARTUPINFO()
    startup.dwFlags = subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = 0
    process = subprocess.Popen([exe], env=env, startupinfo=startup)
    windows = []

    def inspect(hwnd, _):
        if (win32process.GetWindowThreadProcessId(hwnd)[1] == process.pid
                and win32gui.GetWindowText(hwnd) == "Remote Code"):
            windows.append(hwnd)

    try:
        for _ in range(150):
            win32gui.EnumWindows(inspect, None)
            if windows:
                time.sleep(2)
                win32gui.PostMessage(windows[0], 0x10, 0, 0)
                if process.wait(15) != 0:
                    raise RuntimeError("Desktop exit failed")
                return
            if process.poll() is not None:
                break
            time.sleep(.2)
        raise RuntimeError("Desktop window not found")
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(10)


async def mcp(exe, env):
    params = StdioServerParameters(command=str(exe), args=["--sessions"], env=env)
    async with asyncio.timeout(45), Client(params) as client:
        tools = {t.name for t in (await client.list_tools()).tools}
        required = {"remote_operation_history", "remote_upload_file", "remote_exec_async"}
        if not required <= tools:
            raise RuntimeError("Missing MCP tools")
        result = await client.call_tool("remote_list_sessions", {})
        if result.structured_content["data"] != []:
            raise RuntimeError("Unexpected sessions in isolated profile")


def verify_icon(exe, expected):
    with pefile.PE(str(exe), fast_load=True) as pe:
        pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]])

        def read(entry):
            ref = entry.directory.entries[0].data.struct
            return pe.get_data(ref.OffsetToData, ref.Size)

        resources = {e.id: e.directory.entries for e in pe.DIRECTORY_ENTRY_RESOURCE.entries}
        images = {e.id: read(e) for e in resources[3]}
        group = read(resources[14][0])
        count = struct.unpack_from("<H", group, 4)[0]
        actual = {images[struct.unpack_from("<H", group, 18 + i * 14)[0]] for i in range(count)}
        if actual != expected:
            raise RuntimeError(f"Unexpected icon in {exe}")


def verify(out, version):
    payload = out / "RemoteCode"
    gui = payload / "RemoteCtl/RemoteCtl.exe"
    server = payload / "RemoteCode-MCP/RemoteCode-MCP.exe"
    setup = out / f"Remote-Code-Setup-{version}.exe"
    icon = (Path(__file__).parent / "assets/lemon-eclipse.ico").read_bytes()
    count = struct.unpack_from("<H", icon, 4)[0]
    expected = set()
    for i in range(count):
        size, offset = struct.unpack_from("<II", icon, 14 + i * 16)
        expected.add(icon[offset:offset + size])
    if count != 9 or (payload / "RemoteCtl/_internal/assets/lemon-eclipse.ico").read_bytes() != icon:
        raise RuntimeError("Missing icon sizes or mismatched tray asset")
    for exe in gui, server, setup:
        verify_icon(exe, expected)
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, USERPROFILE=tmp, HOME=tmp, CODEX_HOME=tmp)
        previews = Path(tmp) / "preview"
        subprocess.run([gui, "--render", previews, "--preview-scale", "1.5"],
                       env=env, check=True, timeout=45, creationflags=subprocess.CREATE_NO_WINDOW)
        for page in ("home", "workspace", "permission"):
            with (previews / f"{page}.png").open("rb") as image:
                header = image.read(24)
            if header[:8] != b"\x89PNG\r\n\x1a\n" or struct.unpack(">II", header[16:]) != (1920, 1080):
                raise RuntimeError(f"Unexpected Qt preview: {page}")
        desktop(gui, env)
        asyncio.run(mcp(server, env))
    path = shutil.make_archive(str(out / f"RemoteCtl-{version}-windows-x64"), "zip", payload)
    with zipfile.ZipFile(path) as archive:
        if archive.testzip():
            raise RuntimeError("ZIP CRC failed")
        for f in gui, server, payload / "QUICKSTART.md":
            if archive.read(f.relative_to(payload).as_posix()) != f.read_bytes():
                raise RuntimeError(f"ZIP differs from {f}")


if __name__ == "__main__":
    verify(Path(sys.argv[1]).resolve(), sys.argv[2])
