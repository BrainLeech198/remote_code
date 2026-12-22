"""Controller MCP CLI and subprocess protocol checks."""

import importlib.util
import json
import os
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from types import ModuleType
from unittest.mock import patch

from remotectl import __version__
from remotectl.__main__ import main


ROOT = Path(__file__).resolve().parents[1]
CLI = ["-m", "remotectl"]
SERVER = [*CLI, "mcp", "--profile", "GamePC"]
HAS_MCP = importlib.util.find_spec("mcp") is not None

SDK_PROBE = """
import asyncio
import sys

from unittest.mock import patch
from mcp import Client, StdioServerParameters
import mcp.client.stdio as stdio

async def probe():
    processes = []
    spawn = stdio._create_platform_compatible_process

    async def observe_spawn(**kwargs):
        process = await spawn(**kwargs)
        processes.append(process)
        return process

    params = StdioServerParameters(command=sys.executable, args=sys.argv[1:])
    with patch.object(stdio, "_create_platform_compatible_process", observe_spawn):
        async with Client(params) as client:
            for _ in range(2):
                result = await client.list_tools()
                if [tool.name for tool in result.tools] != ["remote_health"]:
                    raise AssertionError(result.tools)
                tool = result.tools[0]
                assert tool.input_schema == {"type": "object", "properties": {}, "additionalProperties": False}
                assert tool.annotations.read_only_hint is True
            route = "discover" if client.session.discover_result is not None else "initialize"
            version = client.protocol_version
    assert len(processes) == 1 and processes[0].returncode == 0, [
        process.returncode for process in processes
    ]
    print(version, route, "lists=2", "exit=0")


asyncio.run(asyncio.wait_for(probe(), timeout=10))
"""


class McpCliTests(unittest.TestCase):
    def setUp(self):
        contexts = ExitStack()
        self.addCleanup(contexts.close)
        home = contexts.enter_context(tempfile.TemporaryDirectory())
        self.env = os.environ.copy()
        self.env.pop("PYTHONPATH", None)
        self.env.update(
            HOME=home,
            USERPROFILE=home,
            PYTHONIOENCODING="utf-8",
            REMOTE_URL="http://unused.invalid",
            REMOTE_TOKEN="test-env-token",
        )
        config = Path(home, ".remotectl")
        config.mkdir()
        (config / "sessions.json").write_text(
            json.dumps({
                "active": "OfficePC",
                "profiles": {"OfficePC": {
                    "url": "http://unused.invalid",
                    "token": "test-session-token",
                }},
            }),
            encoding="utf-8",
        )

    def run_python(self, *args, input_text=""):
        return subprocess.run(
            [sys.executable, *args], cwd=ROOT, env=self.env,
            input=input_text, capture_output=True, encoding="utf-8", timeout=15,
        )

    def test_fix01_invalid_arguments_do_not_echo_values(self):
        for extra in [
            ["--token=FAKE_TOKEN_X"], ["--token", "FAKE_TOKEN_X"],
            ["--url=FAKE_URL_X"], ["--url", "FAKE_URL_X"],
            ["--unknown=FAKE_UNKNOWN_X"], ["FAKE_POSITION_X"],
            ["--help=FAKE_HELP_X"], ["-h=FAKE_HELP_X"],
            ["--pretty", "--token", "FAKE_TOKEN_X", "--url=FAKE_URL_X",
             "FAKE_POSITION_X"],
        ]:
            with self.subTest(extra=extra):
                result = self.run_python("-S", *SERVER, *extra)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                self.assertIn("error", result.stderr.lower())
                self.assertNotIn("FAKE_", result.stderr)

    def test_fix01_install_hint_uses_current_interpreter(self):
        result = self.run_python("-S", *SERVER)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        executable = sys.executable.replace("'", "''")
        self.assertIn(f"& '{executable}' -m pip install -r requirements-mcp.txt",
                      result.stderr)

    def test_fix01_install_hint_quotes_powershell_path(self):
        executable = r"C:\Program Files\O'Brien\python.exe"
        code = ("import sys; from remotectl.__main__ import main; "
                "sys.executable = sys.argv[1]; "
                "sys.exit(main(['mcp', '--profile', 'GamePC']))")
        result = self.run_python("-S", "-c", code, executable)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn(
            r"& 'C:\Program Files\O''Brien\python.exe' -m pip install -r requirements-mcp.txt",
            result.stderr,
        )

    def test_fix01_transitive_import_error_is_not_missing_sdk(self):
        code = """
import builtins
from remotectl.__main__ import main
original = builtins.__import__
def guarded(name, *args, **kwargs):
    if name == 'mcp':
        raise ModuleNotFoundError('synthetic dependency failure', name='anyio')
    return original(name, *args, **kwargs)
builtins.__import__ = guarded
try:
    main(['mcp', '--profile', 'GamePC'])
except ModuleNotFoundError as error:
    assert error.name == 'anyio'
else:
    raise AssertionError('dependency error was swallowed')
"""
        result = self.run_python("-S", "-c", code)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertNotIn("pip install", result.stderr)

    def test_fix01_other_cli_options_remain_available(self):
        from remotectl.__main__ import build_parser

        args = build_parser().parse_args(["health", "--profile", "GamePC", "--pretty"])
        self.assertEqual(args.profile, "GamePC")
        self.assertTrue(args.pretty)

    def test_help_version_and_manifest_without_sdk(self):
        for args in [("--help",), ("mcp", "--help"), ("--version",), ("manifest",)]:
            with self.subTest(args=args):
                result = self.run_python("-S", *CLI, *args)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr, "")
                if args[-1] == "--help":
                    self.assertIn("mcp", result.stdout)
                elif args[-1] == "--version":
                    self.assertEqual(result.stdout.strip(), f"remotectl {__version__}")
                else:
                    manifest = json.loads(result.stdout)
                    self.assertTrue(manifest["ok"])
                    self.assertEqual(manifest["action"], "manifest")

    def test_invalid_arguments(self):
        for args in [
            [], ["--profile"], ["--profile="], ["--profile", "  "],
            ["--profile", "GamePC", "--profile", "GamePC"],
            ["--prof", "GamePC"],
            *[["--profile", "GamePC", option] for option in
              ("--url=http://unused.invalid", "--token=fake", "--pretty")],
        ]:
            with self.subTest(args=args):
                result = self.run_python("-S", *CLI, "mcp", *args)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(result.stdout, "")

    def test_missing_sdk(self):
        isolated = self.run_python(
            "-S", "-c",
            "import importlib.util, sys; "
            "assert importlib.util.find_spec('mcp') is None; "
            "import remotectl.controller.mcp_server; "
            "assert 'mcp' not in sys.modules",
        )
        self.assertEqual(isolated.returncode, 0, isolated.stderr)
        result = self.run_python("-S", *SERVER)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertIn("-r requirements-mcp.txt", result.stderr)

    def test_exact_profile_is_handed_off_without_resolving_session(self):
        def unexpected_call(*args, **kwargs):
            self.fail("MCP startup accessed a session or remote connection")

        targets = (
            "remotectl.core.session._load_store",
            "remotectl.core.session.ensure_config_dir",
            "remotectl.core.session.get_connection",
            "remotectl.core.session.get_named_connection",
            "remotectl.controller.client.RemoteClient.from_args",
            "remotectl.controller.client.RemoteClient.health_once",
            "socket.create_connection",
        )
        entry = ModuleType("remotectl.controller.mcp_server.server")
        calls = []
        entry.run_mcp = calls.append
        profile = "  中文 GamePC  "
        with ExitStack() as guards:
            for target in targets:
                guards.enter_context(patch(target, side_effect=unexpected_call))
            guards.enter_context(patch.dict(sys.modules, {entry.__name__: entry}))
            self.assertEqual(main(["mcp", "--profile", profile]), 0)
        self.assertEqual(calls, [profile])

    @unittest.skipUnless(HAS_MCP, "requires the optional MCP SDK")
    def test_profile_reaches_server_context(self):
        from remotectl.controller.mcp_server import server as module

        def unexpected_call(*args, **kwargs):
            self.fail("MCP startup accessed a session or remote connection")

        @asynccontextmanager
        async def fake_stdio():
            yield "read", "write"

        async def fake_run(server, read, write, options):
            self.assertEqual((read, write), ("read", "write"))
            self.assertIsNotNone(options)

        profile = "  中文 GamePC  "
        with ExitStack() as guards:
            for target in (
                "remotectl.core.session._load_store",
                "remotectl.core.session.ensure_config_dir",
                "remotectl.core.session.get_connection",
                "remotectl.core.session.get_named_connection",
                "remotectl.controller.client.RemoteClient.from_args",
                "remotectl.controller.client.RemoteClient.health_once",
                "socket.create_connection",
            ):
                guards.enter_context(patch(target, side_effect=unexpected_call))
            create = guards.enter_context(patch.object(
                module, "create_server", wraps=module.create_server))
            guards.enter_context(patch.object(module, "stdio_server", fake_stdio))
            guards.enter_context(patch.object(module.Server, "run", fake_run))
            self.assertEqual(main(["mcp", "--profile", profile]), 0)
            create.assert_called_once_with(profile)

    @unittest.skipUnless(HAS_MCP, "requires the optional MCP SDK")
    def test_legacy_stdio(self):
        deadline = time.monotonic() + 15
        responses = queue.Queue()
        with tempfile.TemporaryFile() as stderr:
            with subprocess.Popen(
                [sys.executable, *SERVER], cwd=ROOT, env=self.env,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr,
                text=True, encoding="utf-8",
            ) as process:
                def read_stdout():
                    for line in process.stdout:
                        responses.put(line)
                    responses.put(None)

                reader = threading.Thread(target=read_stdout, daemon=True)
                reader.start()

                def receive():
                    return responses.get(timeout=max(0, deadline - time.monotonic()))

                def send(method, *, request_id=None, params=None, raw=False):
                    message = {"jsonrpc": "2.0", "method": method}
                    if params is not None:
                        message["params"] = params
                    if request_id is not None:
                        message["id"] = request_id
                    process.stdin.write(json.dumps(message) + "\n")
                    process.stdin.flush()
                    if request_id is None:
                        return
                    line = receive()
                    self.assertIsNotNone(line, "MCP closed stdout before replying")
                    reply = json.loads(line)
                    self.assertEqual(reply["jsonrpc"], "2.0")
                    self.assertEqual(reply["id"], request_id)
                    if raw:
                        return reply
                    self.assertIn("result", reply)
                    return reply["result"]

                try:
                    result = send("initialize", request_id=1, params={
                        "protocolVersion": "2025-11-25",
                        "capabilities": {},
                        "clientInfo": {"name": "remotectl-test", "version": "1"},
                    })
                    self.assertEqual(result["protocolVersion"], "2025-11-25")
                    self.assertEqual(result["serverInfo"]["name"], "remotectl")
                    self.assertEqual(result["serverInfo"]["version"], __version__)
                    self.assertIn("tools", result["capabilities"])
                    self.assertFalse(result["capabilities"]["tools"].get("listChanged"))
                    send("notifications/initialized")
                    tools = send("tools/list", request_id=2)["tools"]
                    self.assertEqual([tool["name"] for tool in tools], ["remote_health"])
                    self.assertEqual(tools[0]["inputSchema"], {
                        "type": "object", "properties": {}, "additionalProperties": False,
                    })
                    self.assertTrue(tools[0]["annotations"]["readOnlyHint"])
                    self.assertIsInstance(send("ping", request_id=3), dict)
                    self.assertEqual(send("tools/list", request_id=4)["tools"], tools)
                    cases = [
                        {"name": "remote_health", "arguments": {"token": "FAKE_MARKER"}},
                        {"name": "FAKE_MARKER", "arguments": {}},
                        {"name": "remote_health", "arguments": ["FAKE_MARKER"]},
                        {"name": "remote_health", "arguments": "FAKE_MARKER"},
                        {"name": "remote_health", "arguments": False},
                        {"name": "remote_health", "arguments": None},
                    ]
                    for request_id, params in enumerate(cases, 5):
                        reply = send("tools/call", request_id=request_id, params=params, raw=True)
                        self.assertNotIn("FAKE_MARKER", json.dumps(reply))
                        if "result" in reply:
                            self.assertTrue(reply["result"]["isError"], reply)
                        else:
                            self.assertIn("error", reply)
                    process.stdin.close()
                    self.assertEqual(process.wait(timeout=max(0, deadline - time.monotonic())), 0)
                    self.assertIsNone(receive(), "Unexpected trailing MCP stdout")
                    stderr.seek(0)
                    self.assertNotIn(b"FAKE_MARKER", stderr.read())
                except (queue.Empty, OSError, ValueError, AssertionError,
                        subprocess.TimeoutExpired) as error:
                    stderr.seek(0)
                    self.fail(f"{error!r}; stderr={stderr.read().decode('utf-8', 'replace')}")
                finally:
                    if process.poll() is None:
                        process.kill()
                    reader.join(timeout=2)

    @unittest.skipUnless(HAS_MCP, "requires the optional MCP SDK")
    def test_sdk_default_stdio(self):
        result = self.run_python("-c", SDK_PROBE, *SERVER)
        self.assertEqual(result.returncode, 0, result.stderr)
        protocol = result.stdout.strip()
        self.assertRegex(protocol, r"^\d{4}-\d{2}-\d{2} (discover|initialize) lists=2 exit=0$")
        print(f"SDK stdio: {protocol}")

