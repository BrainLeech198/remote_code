from pathlib import Path

root = Path(SPECPATH).resolve().parents[1]
icon = str(root / "packaging/lan/assets/lemon-eclipse.ico")
a = Analysis([str(root / "packaging/lan/agent_entry.py")],
             pathex=[str(root)], binaries=[], datas=[(icon, "assets")],
             hiddenimports=["psutil._pswindows", "cryptography.hazmat.bindings._rust"],
             excludes=["remotectl.controller", "remotectl.agent.server",
                       "remotectl.agent.runtime", "remotectl.agent.tunnel", "mcp"])
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="RemoteCtl-Agent",
          icon=icon, console=False, debug=False, strip=False, upx=False)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False,
               name="RemoteCtl-Agent")
