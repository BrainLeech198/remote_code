"""Opt-in Windows exercise. Run python -m tests.desktop_loopback on a free desktop.

Uses only 127.0.0.1 and a temporary session. Moves the mouse, captures the
primary screen in memory, and types into the test field. No screenshots saved.
"""
import asyncio
import base64
from pathlib import Path
import sys
import tempfile
import threading
import tkinter as tk
from unittest.mock import patch

from mcp import Client, StdioServerParameters

from remotectl.agent.lan import Server
from remotectl.core import lan


async def exercise(root, entry, server, der, home):
    pairing = server.pairing
    req = pairing.begin("Loopback test")
    pairing.decide(req["id"], req["code"], True, remote_control=True)
    claim = pairing.claim(req["id"], req["secret"])
    record = dict(ip="127.0.0.1", port=server.server_address[1],
                  der=base64.b64encode(der).decode(), token=claim["token"], expires=claim["expires"])
    with patch.object(Path, "home", return_value=home):
        lan.save_record("Loopback", record)
    # Permit only this fixture's loopback target inside the child test process.
    code = ("from remotectl.core import lan; import ipaddress; "
            "lan._PRIVATE=(ipaddress.ip_network('127.0.0.1/32'),); "
            "from remotectl.controller.mcp_server.server import run_mcp; run_mcp('Loopback',True)")
    params = StdioServerParameters(command=sys.executable, args=["-B", "-c", code],
                                   cwd=Path(__file__).resolve().parents[1],
                                   env={"USERPROFILE": str(home), "HOME": str(home)})

    async def call(name, **args):
        response = await client.call_tool(name, args)
        if response.is_error or not response.structured_content["ok"]:
            raise RuntimeError(name, response.structured_content.get("error_code"))
        return response.structured_content["data"]

    async with Client(params) as client:
        result = await call("remote_exec", command=(
            "$p = Start-Process -FilePath whoami.exe -ArgumentList '/?' -NoNewWindow -Wait -PassThru; "
            "if ($p.ExitCode -ne 0) { throw 'launch failed' }; "
            "[Console]::WriteLine('launched'); [Console]::Error.WriteLine('marker'); exit 7"))
        assert result["exit_code"] == 7 and "launched" in result["stdout"] and "marker" in result["stderr"]
        print("PowerShell, app launch, stdout, stderr, exit code OK", flush=True)
        root.deiconify()
        root.lift()
        entry.focus_force()
        await asyncio.sleep(.25)
        image = await client.call_tool("remote_screenshot", {"max_width": 1280})
        assert not image.is_error and image.content[-1].mime_type == "image/jpeg"
        assert base64.b64decode(image.content[-1].data).startswith(b"\xff\xd8")
        frame = image.structured_content["data"]
        print("JPEG OK", frame["image_width"], frame["image_height"], flush=True)

        def check_focus():
            if root.focus_displayof() != entry:
                raise RuntimeError("Test field lost focus, aborting")

        check_focus()
        x = entry.winfo_rootx() + entry.winfo_width() // 2
        y = entry.winfo_rooty() + entry.winfo_height() // 2
        assert root.winfo_containing(x, y) == entry
        assert (root.winfo_screenwidth(), root.winfo_screenheight()) == (frame["screen_width"], frame["screen_height"])
        clicks = []
        entry.bind("<Button-1>", lambda event: clicks.append(True))
        await call("remote_click", frame=frame["frame"],
                   x=round(x * frame["image_width"] / frame["screen_width"]),
                   y=round(y * frame["image_height"] / frame["screen_height"]))
        await asyncio.sleep(.15)
        assert clicks
        check_focus()
        await call("remote_type", text="Remote 中文42")
        await asyncio.sleep(.15)
        assert entry.get() == "Remote 中文42"
        check_focus()
        await call("remote_key", keys="BACKSPACE")
        await asyncio.sleep(.15)
        assert entry.get() == "Remote 中文4"
        pairing.stop_remote_control()
        denied = await client.call_tool("remote_screenshot", {})
        assert denied.structured_content["error_code"] == "unauthorized"
        print("mouse, Unicode, BACKSPACE, revocation OK")


async def main():
    root = tk.Tk()
    root.withdraw()
    root.title("Remote Code · Local MCP test")
    root.geometry("480x120+100+100")
    entry = tk.Entry(root, font=("", 16))
    entry.pack(fill="both", expand=True, padx=16, pady=16)
    der, key = lan.certificate("127.0.0.1")
    server = Server(("127.0.0.1", 0), lan.server_context(der, key))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    async def pump():
        while True:
            root.update()
            await asyncio.sleep(.01)
    ui = asyncio.create_task(pump())
    try:
        with tempfile.TemporaryDirectory() as tmp:
            await asyncio.wait_for(exercise(root, entry, server, der, Path(tmp)), 45)
    finally:
        ui.cancel()
        server.stop()
        thread.join(5)
        root.destroy()


if __name__ == "__main__":
    asyncio.run(main())
