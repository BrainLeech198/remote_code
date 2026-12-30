from pathlib import Path

root = Path(SPECPATH).resolve().parents[1]
icon = str(root / "packaging/lan/assets/lemon-eclipse.ico")
a = Analysis([str(root / "packaging/lan/desktop_entry.py")],
             pathex=[str(root)], binaries=[], datas=[(icon, "assets"), (str(root / "remotectl/install_update.ps1"), "remotectl"),
                 (str(root / "remotectl/ui/Main.qml"), "remotectl/ui")],
             hiddenimports=["pystray._win32", "psutil._pswindows", "cryptography.hazmat.bindings._rust",
                            "zeroconf._utils.ipaddress"],
             excludes=["mcp", "remotectl.controller.mcp_server"])
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="RemoteCtl",
          icon=icon, console=False, debug=False, strip=False, upx=False)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="RemoteCtl")
