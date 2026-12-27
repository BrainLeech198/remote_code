from pathlib import Path

root = Path(SPECPATH).resolve().parents[1]
a = Analysis(
    [str(root / "packaging/lan/mcp_entry.py")],
    pathex=[str(root)],
    hiddenimports=["psutil._pswindows"],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="RemoteCode-MCP",
          console=True, upx=False)
coll = COLLECT(exe, a.binaries, a.datas, upx=False, name="RemoteCode-MCP")
