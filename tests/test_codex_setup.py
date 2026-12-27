"""Source and installed Codex launch configuration."""
import asyncio
from pathlib import Path
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from remotectl import codex_setup


class CodexSetupTests(unittest.TestCase):
    def test_source_command_starts_mcp_and_preserves_existing_config(self):
        from mcp import Client, StdioServerParameters
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            path.write_text('[example]\nlabel = "keep"\n', encoding="utf-8")
            exe, args, cwd = codex_setup.mcp_command("local-demo")
            codex_setup.write_config(path, exe, "local-demo", args=args, cwd=cwd)
            config = tomllib.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(config["example"]["label"], "keep")
            server = config["mcp_servers"]["remote-code"]

            async def probe():
                async with Client(StdioServerParameters(**server)) as client:
                    names = {tool.name for tool in (await client.list_tools()).tools}
                    self.assertTrue({"remote_exec", "remote_screenshot", "remote_click",
                                     "remote_key", "remote_type"} <= names)

            asyncio.run(asyncio.wait_for(probe(), 30))
            # Switching back to the packaged entry removes the source cwd and Python flags.
            codex_setup.write_config(path, "RemoteCode-MCP.exe", "replacement")
            config = tomllib.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(config["mcp_servers"]["remote-code"],
                             {"command": "RemoteCode-MCP.exe", "args": ["--profile", "replacement"]})

    def test_do_not_replace_manual_server(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            initial = b'[mcp_servers.remote-code]\ncommand = "manual"\n'
            path.write_bytes(initial)
            with self.assertRaises(ValueError):
                codex_setup.write_config(path, "test", "example")
            self.assertEqual(path.read_bytes(), initial)

    def test_packaged_command(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            desktop = root / "RemoteCtl" / "RemoteCtl.exe"
            mcp = root / "RemoteCode-MCP" / "RemoteCode-MCP.exe"
            mcp.parent.mkdir()
            with patch.object(codex_setup.sys, "frozen", True, create=True), \
                    patch.object(codex_setup.sys, "executable", str(desktop)):
                with self.assertRaises(ValueError):
                    codex_setup.mcp_command("demo")
                mcp.touch()
                self.assertEqual(codex_setup.mcp_command("demo"), (mcp, ["--profile", "demo"], None))
