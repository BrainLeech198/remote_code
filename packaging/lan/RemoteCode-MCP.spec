from pathlib import Path

root = Path(SPECPATH).resolve().parents[1]
icon = str(root / "packaging/lan/assets/lemon-eclipse.ico")
a = Analysis(
    [str(root / "packaging/lan/mcp_entry.py")],
    pathex=[str(root)],
    hiddenimports=["psutil._pswindows"],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="RemoteCode-MCP",
          icon=icon, console=True, upx=False)
coll = COLLECT(exe, a.binaries, a.datas, upx=False, name="RemoteCode-MCP")
