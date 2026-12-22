"""Strict named health queries, using isolated configuration and loopback services."""

import asyncio
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import queue
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from unittest.mock import Mock, patch

from remotectl.agent.server import AgentHandler, create_server
from remotectl.controller import client
from remotectl.controller.client import RemoteClient
from remotectl.controller.mcp_server import connection
from remotectl.core import session

ROOT = Path(__file__).resolve().parents[1]
HAS_MCP = importlib.util.find_spec("mcp") is not None
HAS_CRYPTO = importlib.util.find_spec("cryptography") is not None


@contextmanager
def serving(server):
    thread = threading.Thread(target=server.serve_forever,
                              kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        if thread.is_alive():
            raise AssertionError("test server did not stop")


def url_for(server):
    return "http://127.0.0.1:%d" % server.server_address[1]


def counted_agent(token):
    server = create_server(port=0, token=token)
    server.requests_seen = []
    server.hosts_seen = []

    class CountingHandler(AgentHandler):
        def do_POST(self):
            server.hosts_seen.append(self.headers.get("Host"))
            server.requests_seen.append((self.path, self.headers.get("X-Token") == token))
            super().do_POST()

        def _read_body(self):
            body = super()._read_body()
            server.last_body = body
            return body

    server.RequestHandlerClass = CountingHandler
    return server


class FixtureHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        self.server.seen.append((self.path, json.loads(body)))
        self.server.hosts_seen.append(self.headers.get("Host"))
        self.server.auth_checks.append(self.headers.get("X-Token") == self.server.expected_token)
        self.server.started.set()
        if self.server.mode == "slow":
            self.server.release.wait(3)
        mode = self.server.mode
        status, data = 200, self.server.payload
        if mode == "redirect":
            status = 302
        elif mode == "http_fake":
            status = 500
        elif mode == "unauthorized":
            status = 401
        elif mode == "forbidden":
            status, data = 403, {"ok": False, "error_code": "forbidden"}
        raw = b"not-json PRIVATE_MARKER" if mode == "invalid" else json.dumps(data).encode()
        if mode in ("deep", "deep_403"):
            raw = b"[" * 5000 + b"]" * 5000
            if mode == "deep_403":
                status = 403
        if mode == "large":
            raw = b"x" * 70000
        try:
            self.send_response(status)
            if mode == "redirect":
                self.send_header("Location", self.server.location)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        except OSError:
            pass


def fixture_server(host="127.0.0.1"):
    class IPv6Server(ThreadingHTTPServer):
        address_family = socket.AF_INET6

    server_type = IPv6Server if ":" in host else ThreadingHTTPServer
    server = server_type((host, 0), FixtureHandler)
    server.seen = []
    server.hosts_seen = []
    server.auth_checks = []
    server.expected_token = "test-A"
    server.started = threading.Event()
    server.release = threading.Event()
    server.mode = "normal"
    server.location = ""
    server.payload = {"ok": True, "action": "health", "platform": "test-os",
                      "data": {"ok": True, "host": "TEST-HOST", "user": "TEST-USER",
                               "platform": "test-os", "extra": "PRIVATE_MARKER"},
                      "extra": "PRIVATE_MARKER"}
    return server


class DripHandler(BaseHTTPRequestHandler):
    """Keep sending before an idle socket timeout, for up to four seconds."""

    def log_message(self, *args):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        server = self.server
        with server.lock:
            server.started_count += 1
            server.peak_active = max(server.peak_active, server.started_count - server.finished_count)
            if server.trace is not None:
                server.trace("server_received")
            if server.started_count == server.expected_count:
                server.all_started.set()
        try:
            if server.mode == "headers":
                self.connection.sendall(b"HTTP/1.1 200 OK\r\nX-Slow: ")
            else:
                status = b"403 Forbidden" if server.mode == "403" else b"200 OK"
                self.connection.sendall(b"HTTP/1.1 " + status +
                                        b"\r\nContent-Length: 4096\r\n\r\n")
            end = time.monotonic() + 4
            while time.monotonic() < end:
                self.connection.sendall(b" ")
                time.sleep(0.03)
        except OSError:
            pass
        finally:
            with server.lock:
                server.finished_count += 1
                if server.finished_count == server.expected_count:
                    server.all_finished.set()


class DripServer(ThreadingHTTPServer):
    # Accept all eight simultaneous connections without overflowing the test backlog.
    request_queue_size = 32


def drip_server(count, mode="body"):
    server = DripServer(("127.0.0.1", 0), DripHandler)
    server.mode = mode
    server.expected_count = count
    server.started_count = server.finished_count = 0
    server.peak_active = 0
    server.lock = threading.Lock()
    server.all_started = threading.Event()
    server.all_finished = threading.Event()
    server.trace = None
    return server


def wait_for_workers(timeout):
    """Verify every real worker returned its slot within one shared grace period."""
    end = time.monotonic() + timeout
    acquired = 0
    try:
        for _ in range(8):
            if not connection._SLOTS.acquire(timeout=max(0, end - time.monotonic())):
                return False
            acquired += 1
        return True
    finally:
        for _ in range(acquired):
            connection._SLOTS.release()


@contextmanager
def trace_health_workers(server):
    """Collect stage timings without changing the request or worker lifetime."""
    events = []
    lock = threading.Lock()
    submit = connection._WORKERS.submit
    query = connection._query
    read = session.get_named_connection
    connect = client.RequestDeadline.connect

    def mark(stage):
        with lock:
            events.append((stage, time.monotonic()))

    def traced_submit(*args, **kwargs):
        mark("submitted")
        future = submit(*args, **kwargs)
        future.add_done_callback(lambda _: mark("future_done"))
        return future

    def traced_query(*args, **kwargs):
        mark("worker_started")
        try:
            return query(*args, **kwargs)
        finally:
            mark("worker_returned")

    def traced_read(*args, **kwargs):
        mark("config_start")
        try:
            return read(*args, **kwargs)
        finally:
            mark("config_end")

    def traced_connect(*args, **kwargs):
        mark("connect_start")
        try:
            return connect(*args, **kwargs)
        finally:
            mark("connect_end")

    server.trace = mark
    try:
        with patch.object(connection._WORKERS, "submit", traced_submit), \
             patch.object(connection, "_query", traced_query), \
             patch.object(session, "get_named_connection", traced_read), \
             patch.object(client.RequestDeadline, "connect", traced_connect):
            yield events
    finally:
        server.trace = None


def stage_summary(events, start):
    stages = {}
    for stage, when in events:
        stages.setdefault(stage, []).append(round((when - start) * 1000, 1))
    return {stage: (len(times), min(times), max(times)) for stage, times in stages.items()}


@contextmanager
def stdio_probe(env, profile="GamePC"):
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as stderr:
        process = subprocess.Popen(
            [sys.executable, "-m", "remotectl", "mcp", "--profile", profile],
            cwd=ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=stderr, text=True, encoding="utf-8")
        messages = queue.Queue()
        lines = []

        def read():
            for line in process.stdout:
                lines.append(line)
                messages.put(line)

        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        try:
            def send(method, params=None, request_id=None):
                message = {"jsonrpc": "2.0", "method": method}
                if params is not None:
                    message["params"] = params
                if request_id is not None:
                    message["id"] = request_id
                process.stdin.write(json.dumps(message) + "\n")
                process.stdin.flush()

            def receive(request_id):
                reply = json.loads(messages.get(timeout=10))
                if reply.get("id") != request_id:
                    raise AssertionError("unexpected protocol response")
                return reply

            send("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                "clientInfo": {"name": "test", "version": "1"}}, 1)
            receive(1)
            send("notifications/initialized")
            yield process, send, receive, lines, stderr
        finally:
            if not process.stdin.closed:
                process.stdin.close()
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)
            reader.join(timeout=2)
            process.stdout.close()


class NamedSessionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name, "missing", "sessions.json")
        self.config = patch.object(session, "SESSIONS_FILE", str(self.path))
        self.config.start()
        self.addCleanup(self.config.stop)

    def write(self, value):
        self.path.parent.mkdir(exist_ok=True)
        self.path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")

    def test_missing_does_not_create_directory(self):
        with self.assertRaises(session.NamedSessionError) as caught:
            session.get_named_connection("GamePC")
        self.assertEqual(caught.exception.code, "no_session")
        self.assertFalse(self.path.parent.exists())

    def test_exact_name_ignores_active_and_environment(self):
        self.write({"active": "Office", "profiles": {
            "  中文 GamePC  ": {"url": "http://127.0.0.1:1234", "token": "test-A"},
            "Office": {"url": "http://127.0.0.1:2345", "token": "test-B"},
            "broken": None,
        }})
        with patch.dict("os.environ", {"REMOTE_URL": "http://127.0.0.1:2345",
                                      "REMOTE_TOKEN": "test-B"}):
            self.assertEqual(session.get_named_connection("  中文 GamePC  "),
                             ("http://127.0.0.1:1234", "test-A"))
            for name in ("中文 GamePC", "  中文 gamepc  "):
                with self.assertRaises(session.NamedSessionError) as caught:
                    session.get_named_connection(name)
                self.assertEqual(caught.exception.code, "no_session")
            self.assertEqual(session.get_connection("  中文 GamePC  ")[2], "environment")

    def test_invalid_config_and_records(self):
        cases = [None, [], {}, {"profiles": []}, {"profiles": {"GamePC": None}}]
        for value in cases:
            with self.subTest(value=value):
                self.write(value)
                with self.assertRaises(session.NamedSessionError) as caught:
                    session.get_named_connection("GamePC")
                self.assertEqual(caught.exception.code, "session_config_error")
        for url, token in [
            ("ftp://example.test", "test"), ("http://user@example.test", "test"),
            ("http://example.test?x", "test"), ("http://example.test/#x", "test"),
            ("http://example.test:99999", "test"), ("http://", "test"),
            ("http://[::1]garbage", "test"), ("http://example.test:0", "test"),
            ("http://example.test\\evil", "test"), ("http://example.test\n", "test"),
            ("http://example.test", "test\r\nX: injected"),
            ("http://example.test", ""), ("http://example.test", 1),
        ]:
            with self.subTest(url=url, token=token):
                self.write({"profiles": {"GamePC": {"url": url, "token": token}}})
                with self.assertRaises(session.NamedSessionError) as caught:
                    session.get_named_connection("GamePC")
                self.assertEqual(caught.exception.code, "session_config_error")
        self.path.write_text("{", encoding="utf-8")
        with self.assertRaises(session.NamedSessionError) as caught:
            session.get_named_connection("GamePC")
        self.assertEqual(caught.exception.code, "session_config_error")
        with patch("builtins.open", side_effect=PermissionError("private-marker")):
            with self.assertRaises(session.NamedSessionError) as caught:
                session.get_named_connection("GamePC")
        self.assertEqual(caught.exception.code, "session_config_error")
        self.assertNotIn("private-marker", str(caught.exception))


class HealthTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        home = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.path = Path(home, ".remotectl", "sessions.json")
        self.path.parent.mkdir()
        self.stack.enter_context(patch.object(session, "SESSIONS_FILE", str(self.path)))
        self.env = os.environ.copy()
        for key in list(self.env):
            if key.startswith(("REMOTE_", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")):
                self.env.pop(key)
        self.env.update(HOME=home, USERPROFILE=home, PYTHONIOENCODING="utf-8",
                        REMOTE_URL="http://127.0.0.1:1", REMOTE_TOKEN="test-env",
                        NO_PROXY="127.0.0.1,localhost")

    def write_profiles(self, profiles):
        self.path.write_text(json.dumps({"active": "OfficePC", "profiles": profiles}),
                             encoding="utf-8")

    def query(self):
        value = asyncio.run(connection.query_health("GamePC"))
        return value.data, value.code

    async def tool_value(self, profile="GamePC", arguments=None):
        from remotectl.controller.mcp_server import tools

        response = await tools.call(profile, "remote_health", arguments)
        value = response.structured_content
        self.assertEqual(json.loads(response.content[0].text), value)
        self.assertEqual(len(response.content), 1)
        self.assertEqual(response.is_error, not value["ok"])
        self.assertEqual(set(value), {"ok", "target", "action", "data", "elapsed_ms",
                                      "error_code", "error"})
        self.assertEqual(value["action"], "health")
        return value

    @unittest.skipUnless(HAS_MCP, "requires the optional MCP SDK")
    def test_b1_original_name_on_success(self):
        server = self.stack.enter_context(serving(counted_agent("test-A")))
        name = "  中文 GamePC  "
        self.write_profiles({name: {"url": url_for(server), "token": "test-A"}})
        with patch.object(session, "get_named_connection", wraps=session.get_named_connection) as read:
            value = asyncio.run(self.tool_value(name))
        self.assertTrue(value["ok"])
        self.assertEqual(value["target"], name)
        read.assert_called_once_with(name)
        self.assertEqual(server.requests_seen, [("/exec", True)])

    @unittest.skipUnless(HAS_MCP, "requires the optional MCP SDK")
    def test_b2_checked_name_on_transport_failures(self):
        server = self.stack.enter_context(serving(fixture_server()))
        self.write_profiles({"GamePC": {"url": url_for(server), "token": "test-A"}})
        async def exercise():
            for mode, code in (("unauthorized", "unauthorized"), ("forbidden", "forbidden")):
                server.mode = mode
                value = await self.tool_value()
                self.assertEqual((value["target"], value["error_code"], value["data"]),
                                 ("GamePC", code, None))
            with socket.socket() as unused:
                unused.bind(("127.0.0.1", 0))
                self.write_profiles({"GamePC": {"url": "http://127.0.0.1:%d" %
                                               unused.getsockname()[1], "token": "test-A"}})
                value = await self.tool_value()
                self.assertEqual((value["target"], value["error_code"]),
                                 ("GamePC", "connection_error"))
        asyncio.run(exercise())
        self.assertEqual(len(server.seen), 2)

    @unittest.skipUnless(HAS_MCP, "requires the optional MCP SDK")
    def test_b3_checked_name_on_response_and_local_errors(self):
        server = self.stack.enter_context(serving(fixture_server()))
        self.write_profiles({"GamePC": {"url": url_for(server), "token": "test-A"}})
        async def exercise():
            server.mode = "invalid"
            value = await self.tool_value()
            self.assertEqual((value["target"], value["error_code"]), ("GamePC", "remote_error"))
            server.mode = "normal"
            server.payload["data"]["host"] = "test-A"
            value = await self.tool_value()
            self.assertEqual((value["target"], value["error_code"]), ("GamePC", "remote_error"))
            with patch.object(RemoteClient, "health_once", side_effect=RuntimeError("PRIVATE_MARKER")):
                value = await self.tool_value()
                self.assertEqual((value["target"], value["error_code"]), ("GamePC", "internal_error"))
                self.assertNotIn("PRIVATE_MARKER", json.dumps(value))
        asyncio.run(exercise())

    @unittest.skipUnless(HAS_MCP, "requires the optional MCP SDK")
    def test_b4_unchecked_name_is_null(self):
        async def exercise():
            for contents, code in ((None, "no_session"), ("{", "session_config_error")):
                if contents is not None:
                    self.path.write_text(contents, encoding="utf-8")
                value = await self.tool_value()
                self.assertEqual((value["target"], value["error_code"], value["data"]),
                                 (None, code, None))
            with patch.object(session, "get_named_connection", side_effect=RuntimeError("PRIVATE_MARKER")):
                value = await self.tool_value()
                self.assertEqual((value["target"], value["error_code"]), (None, "internal_error"))
                self.assertNotIn("PRIVATE_MARKER", json.dumps(value))
        with patch.object(RemoteClient, "health_once") as request:
            asyncio.run(exercise())
            request.assert_not_called()

    @unittest.skipUnless(HAS_MCP, "requires the optional MCP SDK")
    def test_b5_colliding_names_never_leave_local_boundary(self):
        server = self.stack.enter_context(serving(fixture_server()))
        url, token = url_for(server), "PRIVATE_NAME_TOKEN_83"
        names = (token, "prefix " + token + " suffix", url, "prefix " + url + " suffix")
        self.write_profiles({name: {"url": url, "token": token} for name in names})
        async def exercise():
            for name in names:
                with self.subTest(name_kind=names.index(name)):
                    value = await self.tool_value(name)
                    self.assertEqual((value["target"], value["error_code"], value["data"]),
                                     (None, "session_config_error", None))
                    self.assertNotIn(token, json.dumps(value))
                    self.assertNotIn(url, json.dumps(value))
        asyncio.run(exercise())
        if HAS_MCP:
            with stdio_probe(self.env, profile=names[1]) as (process, send, receive, lines, stderr):
                send("tools/call", {"name": "remote_health", "arguments": {}}, 2)
                value = receive(2)["result"]
                self.assertTrue(value["isError"])
                self.assertIsNone(value["structuredContent"]["target"])
                self.assertEqual(json.loads(value["content"][0]["text"]), value["structuredContent"])
                process.stdin.close()
                self.assertEqual(process.wait(timeout=5), 0)
                stderr.seek(0)
                output = "".join(lines) + stderr.read()
                self.assertNotIn(token, output)
                self.assertNotIn(url, output)
        self.assertEqual(server.seen, [])

    @unittest.skipUnless(HAS_MCP, "requires the optional MCP SDK")
    def test_b6_bad_request_and_full_slots_do_not_read(self):
        async def exercise():
            value = await self.tool_value(arguments={"token": "PRIVATE_MARKER"})
            self.assertEqual((value["target"], value["error_code"]), (None, "bad_request"))
            for _ in range(8):
                self.assertTrue(connection._SLOTS.acquire(blocking=False))
            try:
                value = await self.tool_value()
                self.assertEqual((value["target"], value["error_code"]), (None, "timeout"))
            finally:
                for _ in range(8):
                    connection._SLOTS.release()
        with patch.object(session, "get_named_connection") as read, \
                patch.object(RemoteClient, "health_once") as request:
            asyncio.run(exercise())
            read.assert_not_called()
            request.assert_not_called()

    @unittest.skipUnless(HAS_MCP, "requires the optional MCP SDK")
    def test_b7_timeout_before_and_after_target_publication(self):
        server = self.stack.enter_context(serving(fixture_server()))
        self.write_profiles({"GamePC": {"url": url_for(server), "token": "test-A"}})
        original_read, original_health = session.get_named_connection, RemoteClient.health_once
        async def exercise():
            for stage in ("before", "after"):
                with self.subTest(stage=stage):
                    entered, release = threading.Event(), threading.Event()
                    def read(*args, **kwargs):
                        if stage == "before":
                            entered.set()
                            release.wait(3)
                        return original_read(*args, **kwargs)
                    def health(*args, **kwargs):
                        if stage == "after":
                            entered.set()
                            release.wait(3)
                        return original_health(*args, **kwargs)
                    try:
                        with patch.object(connection, "HEALTH_TIMEOUT", 1), \
                                patch.object(session, "get_named_connection", read), \
                                patch.object(RemoteClient, "health_once", health):
                            task = asyncio.create_task(self.tool_value())
                            self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                            value = await task
                            self.assertEqual(value["error_code"], "timeout")
                            self.assertEqual(value["target"], None if stage == "before" else "GamePC")
                            release.set()
                            self.assertTrue(await asyncio.to_thread(wait_for_workers, 1))
                    finally:
                        release.set()
                    self.assertEqual(server.seen, [])
        asyncio.run(exercise())

    @unittest.skipUnless(HAS_MCP, "requires the optional MCP SDK")
    def test_b8_inflight_rotation_collision_is_independent(self):
        first = self.stack.enter_context(serving(fixture_server()))
        second = self.stack.enter_context(serving(fixture_server()))
        second.expected_token = "test-B"
        self.write_profiles({"GamePC": {"url": url_for(first), "token": "test-A"}})
        entered, release = threading.Event(), threading.Event()
        original = RemoteClient.health_once
        def health(client, **kwargs):
            if client.token == "test-A":
                entered.set()
                release.wait(3)
            return original(client, **kwargs)
        async def exercise():
            with patch.object(RemoteClient, "health_once", health):
                task = asyncio.create_task(self.tool_value())
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                    self.write_profiles({"GamePC": {"url": url_for(second), "token": "GamePC"}})
                    rejected = await self.tool_value()
                    self.assertEqual((rejected["target"], rejected["error_code"]),
                                     (None, "session_config_error"))
                    self.assertEqual(second.seen, [])
                finally:
                    release.set()
                value = await task
                self.assertEqual((value["target"], value["error_code"]), ("GamePC", None))
                self.write_profiles({"GamePC": {"url": url_for(second), "token": "test-B"}})
                restored = await self.tool_value()
                self.assertEqual((restored["target"], restored["error_code"]), ("GamePC", None))
        asyncio.run(exercise())
        self.assertEqual(first.auth_checks, [True])
        self.assertEqual(second.auth_checks, [True])

    def test_strict_transport_and_response_validation(self):
        first = self.stack.enter_context(serving(fixture_server()))
        second = self.stack.enter_context(serving(fixture_server()))
        first.location = url_for(second) + "/exec"
        self.write_profiles({"GamePC": {"url": url_for(first), "token": "test-A"}})
        data, code = self.query()
        self.assertEqual(data, {"host": "TEST-HOST", "user": "TEST-USER",
                                "platform": "test-os"})
        self.assertIsNone(code)
        for mode, expected in [("redirect", "remote_error"), ("http_fake", "remote_error"),
                               ("unauthorized", "unauthorized"), ("forbidden", "forbidden"),
                               ("invalid", "remote_error"), ("large", "remote_error")]:
            with self.subTest(mode=mode):
                first.mode = mode
                self.assertEqual(self.query(), (None, expected))
        self.assertEqual(len(first.seen), 7)
        self.assertEqual(second.seen, [])
        self.assertTrue(all(path == "/exec" and body == {"action": "health", "args": {}}
                            for path, body in first.seen))
        first.mode = "normal"
        self.assertIsNone(self.query()[1])
        self.assertEqual(len(first.seen), 8)

    def test_loopback_proxy_isolation_with_observable_control(self):
        target = self.stack.enter_context(serving(fixture_server("127.0.0.2")))
        proxy = self.stack.enter_context(serving(fixture_server()))
        target_url = "http://127.0.0.2:%d" % target.server_address[1]
        proxy_url = url_for(proxy)
        self.write_profiles({"GamePC": {"url": target_url, "token": "test-A"}})

        def control():
            request = urllib.request.Request(target_url + "/exec",
                data=b'{"action":"health","args":{}}', method="POST",
                headers={"X-Token": "test-A"})
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy_url}))
            with opener.open(request, timeout=3) as response:
                self.assertEqual(response.status, 200)

        clean_env = {key: value for key, value in os.environ.items()
                     if not key.lower().endswith("_proxy")}
        for mode in ("explicit", "environment"):
            with self.subTest(mode=mode), ExitStack() as stack:
                stack.enter_context(patch.dict(os.environ, clean_env, clear=True))
                stack.enter_context(patch("urllib.request.proxy_bypass", return_value=False))
                if mode == "explicit":
                    stack.enter_context(patch("urllib.request.getproxies",
                                              return_value={"http": proxy_url}))
                else:
                    os.environ.update(HTTP_PROXY=proxy_url, http_proxy=proxy_url,
                                      NO_PROXY="", no_proxy="")
                before_target, before_proxy = len(target.seen), len(proxy.seen)
                control()
                self.assertEqual(len(target.seen), before_target)
                self.assertEqual(len(proxy.seen), before_proxy + 1)
                self.assertTrue(proxy.auth_checks[-1])
                self.assertIsNone(self.query()[1])
                self.assertEqual(len(target.seen), before_target + 1)
                self.assertTrue(target.auth_checks[-1])
                self.assertEqual(len(proxy.seen), before_proxy + 1)

        with patch("urllib.request.getproxies", return_value={"http": proxy_url}), \
                patch("urllib.request.proxy_bypass", return_value=False):
            self.write_profiles({"GamePC": {"url": "http://remote.test:1234", "token": "test-A"}})
            count = len(proxy.seen)
            self.assertIsNone(self.query()[1])
            self.assertEqual(len(proxy.seen), count + 1)
            self.assertTrue(proxy.auth_checks[-1])

    def test_loopback_host_forms(self):
        for host in ("127.0.0.1", "127.0.0.2", "127.255.255.254", "::1",
                     "0:0:0:0:0:0:0:1", "::ffff:127.0.0.2", "LOCALHOST", "LocalHost."):
            with self.subTest(host=host):
                self.assertTrue(client._is_loopback_host(host))
        for host in ("127.1", "2130706434", "0x7f000002", "0177.0.0.2"):
            with self.subTest(host=host):
                try:
                    self.assertTrue(client._is_loopback_host(host))
                except client.StrictRequestError as exc:
                    self.assertEqual(exc.code, "session_config_error")
        for host in ("192.0.2.1", "remote.test", "::ffff:192.0.2.1"):
            with self.subTest(host=host):
                self.assertFalse(client._is_loopback_host(host))

    def test_numeric_hosts_with_trailing_dot_cannot_reach_proxy(self):
        proxy = self.stack.enter_context(serving(fixture_server()))
        with patch("urllib.request.getproxies", return_value={"http": url_for(proxy)}), \
                patch("urllib.request.proxy_bypass", return_value=False):
            for host in ("127.0.0.2.", "127.1.", "2130706434.", "0x7f000002."):
                with self.subTest(host=host):
                    self.write_profiles({"GamePC": {"url": "http://%s:12345" % host,
                                                  "token": "test-A"}})
                    value = asyncio.run(connection.query_health("GamePC"))
                    self.assertEqual((value.code, value.target), ("session_config_error", None))
                    self.assertEqual(proxy.seen, [])

    def test_mapped_ipv6_authenticated_loopback(self):
        target = self.stack.enter_context(serving(counted_agent("test-A")))
        proxy = self.stack.enter_context(serving(fixture_server()))
        port = target.server_address[1]
        with patch("urllib.request.getproxies", return_value={"http": url_for(proxy)}), \
                patch("urllib.request.proxy_bypass", return_value=False):
            # An independent control proves the proxy can observe requests.
            request = urllib.request.Request("http://127.0.0.1:12345/exec", data=b'{}',
                                             headers={"X-Token": "test-A"})
            with urllib.request.build_opener(urllib.request.ProxyHandler(
                    {"http": url_for(proxy)})).open(request, timeout=3) as response:
                self.assertEqual(response.status, 200)
            self.assertEqual(proxy.auth_checks, [True])
            for host in ("::ffff:127.0.0.1", "::ffff:7f00:1"):
                with self.subTest(host=host):
                    before = len(target.requests_seen)
                    self.write_profiles({"GamePC": {"url": f"http://[{host}]:{port}", "token": "test-A"}})
                    data, code = self.query()
                    self.assertIsNone(code)
                    self.assertIsNotNone(data)
                    self.assertEqual(target.requests_seen[before:], [("/exec", True)])
                    self.assertEqual(target.last_body, {"action": "health", "args": {}})
                    self.assertEqual(target.hosts_seen[-1], f"[{host}]:{port}")
                    self.assertEqual(len(proxy.seen), 1)
                    self.write_profiles({"GamePC": {"url": f"http://[{host}]:{port}", "token": "wrong"}})
                    self.assertEqual(self.query()[1], "unauthorized")
                    self.assertEqual(target.requests_seen[-1], ("/exec", False))
                    self.write_profiles({"GamePC": {"url": f"http://[{host}]:{port}", "token": "test-A"}})
                    self.assertIsNone(self.query()[1])
                    self.assertEqual(target.requests_seen[before:],
                                     [("/exec", True), ("/exec", False), ("/exec", True)])
                    self.assertEqual(len(proxy.seen), 1)

    def test_mapped_socket_setup_failure_releases_and_tries_next_candidate(self):
        mapped = (socket.AF_INET6, socket.SOCK_STREAM, 0, "", ("::ffff:127.0.0.1", 1234, 0, 0))
        native = (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 1234))
        first, second = Mock(), Mock()
        first.setsockopt.side_effect = OSError("test setup failure")
        deadline = client.RequestDeadline(3)
        with patch.object(socket, "getaddrinfo", return_value=[mapped, native]), \
                patch.object(socket, "socket", side_effect=[first, second]):
            self.assertIs(deadline.connect(("test", 1234)), second)
        first.setsockopt.assert_called_once_with(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        first.close.assert_called_once()
        first.connect.assert_not_called()
        second.setsockopt.assert_not_called()
        second.connect.assert_called_once_with(native[4])
        deadline.abort()
        second.close.assert_called_once()

    def test_ipv6_loopback_bypasses_observable_proxy(self):
        try:
            target = fixture_server("::1")
        except OSError:
            self.skipTest("IPv6 loopback bind unavailable")
        self.stack.enter_context(serving(target))
        proxy = self.stack.enter_context(serving(fixture_server()))
        self.write_profiles({"GamePC": {"url": "http://[::1]:%d" % target.server_address[1],
                                        "token": "test-A"}})
        with patch("urllib.request.getproxies", return_value={"http": url_for(proxy)}), \
                patch("urllib.request.proxy_bypass", return_value=False):
            self.assertIsNone(self.query()[1])
        self.assertEqual(target.auth_checks, [True])
        self.assertEqual(proxy.seen, [])

    def test_malformed_and_unexpected_remote_envelopes(self):
        server = self.stack.enter_context(serving(fixture_server()))
        self.write_profiles({"GamePC": {"url": url_for(server), "token": "test-A"}})
        good = server.payload
        cases = [
            {}, {"ok": 1, "action": "health", "data": good["data"]},
            {**good, "action": "other"}, {**good, "platform": "different"},
            {**good, "error_code": "approval_required"}, {**good, "error": "PRIVATE_MARKER"},
            {**good, "data": None}, {**good, "data": {**good["data"], "ok": 1}},
            {**good, "data": {**good["data"], "host": ""}},
            {**good, "data": {**good["data"], "user": 42}},
            {"ok": False, "action": "health", "error_code": "approval_required",
             "data": {"approval_id": "PRIVATE_MARKER"}},
            {"ok": False, "action": "health", "error_code": "unknown",
             "error": "PRIVATE_MARKER"},
        ]
        for payload in cases:
            with self.subTest(payload=payload):
                server.payload = payload
                self.assertEqual(self.query(), (None, "remote_error"))
        self.assertEqual(len(server.seen), len(cases))
        server.payload = good
        self.assertIsNone(self.query()[1])

    def test_connection_refused_and_timeout(self):
        with socket.socket() as unused:
            unused.bind(("127.0.0.1", 0))
            port = unused.getsockname()[1]
        self.write_profiles({"GamePC": {"url": "http://127.0.0.1:%d" % port, "token": "test-A"}})
        self.assertEqual(self.query(), (None, "connection_error"))
        slow = self.stack.enter_context(serving(fixture_server()))
        normal = self.stack.enter_context(serving(fixture_server()))
        normal.expected_token = "test-B"
        slow.mode = "slow"
        self.write_profiles({"GamePC": {"url": url_for(slow), "token": "test-A"}})

        async def exercise():
            with patch.object(connection, "HEALTH_TIMEOUT", 0.25):
                task = asyncio.create_task(connection.query_health("GamePC"))
                self.assertTrue(await asyncio.to_thread(slow.started.wait, 2))
                value = await task
                self.assertEqual((value.data, value.code), (None, "timeout"))
                self.write_profiles({"GamePC": {"url": url_for(normal), "token": "test-B"}})
                self.assertIsNone((await connection.query_health("GamePC"))[1])
                slow.release.set()

        try:
            asyncio.run(exercise())
        finally:
            slow.release.set()
        self.assertEqual(len(slow.seen), 1)
        self.assertEqual(len(normal.seen), 1)
        self.assertEqual(slow.auth_checks, [True])
        self.assertEqual(normal.auth_checks, [True])

    def test_cancel_and_inflight_snapshot(self):
        slow = self.stack.enter_context(serving(fixture_server()))
        normal = self.stack.enter_context(serving(fixture_server()))
        normal.expected_token = "test-B"
        slow.mode = "slow"
        self.write_profiles({"GamePC": {"url": url_for(slow), "token": "test-A"}})

        async def exercise():
            task = asyncio.create_task(connection.query_health("GamePC"))
            self.assertTrue(await asyncio.to_thread(slow.started.wait, 2))
            self.write_profiles({"GamePC": {"url": url_for(normal), "token": "test-B"}})
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertIsNone((await connection.query_health("GamePC"))[1])
            slow.release.set()

        try:
            asyncio.run(exercise())
        finally:
            slow.release.set()
        self.assertEqual(len(slow.seen), 1)
        self.assertEqual(len(normal.seen), 1)
        self.assertEqual(slow.auth_checks, [True])
        self.assertEqual(normal.auth_checks, [True])

    def test_no_session_or_invalid_config_never_connects(self):
        with patch.object(RemoteClient, "health_once") as request:
            self.assertEqual(self.query(), (None, "no_session"))
            self.path.write_text("{", encoding="utf-8")
            self.assertEqual(self.query(), (None, "session_config_error"))
            self.write_profiles({"GamePC": None})
            self.assertEqual(self.query(), (None, "session_config_error"))
            request.assert_not_called()

    def test_local_unexpected_exception_is_safe(self):
        with patch.object(session, "get_named_connection", side_effect=RuntimeError("PRIVATE_MARKER")):
            self.assertEqual(self.query(), (None, "internal_error"))

    def test_deep_json_is_remote_error(self):
        server = self.stack.enter_context(serving(fixture_server()))
        self.write_profiles({"GamePC": {"url": url_for(server), "token": "test-A"}})
        for mode, code in (("deep", "remote_error"), ("deep_403", "unauthorized")):
            with self.subTest(mode=mode):
                server.mode = mode
                self.assertEqual(self.query(), (None, code))
        server.mode = "normal"
        self.assertIsNone(self.query()[1])

    def test_deep_config_is_config_error(self):
        self.path.write_text("[" * 5000 + "]" * 5000, encoding="utf-8")
        self.assertEqual(self.query(), (None, "session_config_error"))

    @unittest.skipUnless(HAS_MCP, "requires the optional MCP SDK")
    def test_allowed_fields_cannot_echo_snapshot_credentials_or_url(self):
        from remotectl.controller.mcp_server import tools

        server = self.stack.enter_context(serving(fixture_server()))
        token = "PRIVATE_TEST_CREDENTIAL_83"
        url = url_for(server)
        self.write_profiles({"GamePC": {"url": url, "token": token}})

        async def exercise():
            for field in ("host", "user", "platform"):
                for value in (token, "prefix " + token + " suffix", "prefix " + url + " suffix"):
                    with self.subTest(field=field, value_kind=value == token):
                        payload = server.payload
                        original = payload["data"][field]
                        original_platform = payload["platform"]
                        payload["data"][field] = value
                        if field == "platform":
                            payload["platform"] = value
                        try:
                            response = await tools.call("GamePC", "remote_health", {})
                            self.assertTrue(response.is_error)
                            self.assertEqual(response.structured_content["error_code"], "remote_error")
                            self.assertIsNone(response.structured_content["data"])
                            self.assertNotIn(token, response.model_dump_json())
                            self.assertNotIn(url, response.model_dump_json())
                        finally:
                            payload["data"][field] = original
                            payload["platform"] = original_platform
            normal = await tools.call("GamePC", "remote_health", {})
            self.assertFalse(normal.is_error)

        asyncio.run(exercise())

    @unittest.skipUnless(HAS_MCP, "requires the optional MCP SDK")
    def test_inflight_redaction_uses_original_snapshot(self):
        from remotectl.controller.mcp_server import tools

        server = self.stack.enter_context(serving(fixture_server()))
        server.mode = "slow"
        server.payload["data"]["host"] = "PRIVATE_OLD_CREDENTIAL"
        self.write_profiles({"GamePC": {"url": url_for(server), "token": "PRIVATE_OLD_CREDENTIAL"}})

        async def exercise():
            task = asyncio.create_task(tools.call("GamePC", "remote_health", {}))
            self.assertTrue(await asyncio.to_thread(server.started.wait, 2))
            self.write_profiles({"GamePC": {"url": url_for(server), "token": "PRIVATE_NEW_CREDENTIAL"}})
            server.release.set()
            response = await task
            self.assertTrue(response.is_error)
            self.assertEqual(response.structured_content["error_code"], "remote_error")
            self.assertNotIn("PRIVATE_OLD_CREDENTIAL", response.model_dump_json())

        try:
            asyncio.run(exercise())
        finally:
            server.release.set()

    def test_drip_body_reclaims_all_slots_and_recovers(self):
        slow = self.stack.enter_context(serving(drip_server(8)))
        normal = self.stack.enter_context(serving(fixture_server()))
        # Baseline traces showed cold connects beginning as late as 559 ms.
        # Keep a 1 s cleanup bound and recover before the 4 s drip ends naturally.
        budget, grace = 1.5, 1.0

        async def exercise():
            with patch.object(connection, "HEALTH_TIMEOUT", budget), trace_health_workers(slow) as events:
                self.assertTrue(await asyncio.to_thread(wait_for_workers, grace))
                for iteration in range(2):
                    slow.started_count = slow.finished_count = 0
                    slow.peak_active = 0
                    slow.all_started.clear()
                    slow.all_finished.clear()
                    self.write_profiles({"GamePC": {"url": url_for(slow), "token": "test-A"}})
                    event_index = len(events)
                    start = time.monotonic()
                    tasks = [asyncio.create_task(connection.query_health("GamePC")) for _ in range(8)]
                    try:
                        self.assertTrue(await asyncio.to_thread(slow.all_started.wait, 2),
                                        f"仅 {slow.started_count}/8 个请求到达慢服务")
                        self.assertEqual(slow.peak_active, 8, "八个慢请求必须同时在途")
                        values = await asyncio.gather(*tasks)
                        self.assertEqual([(v.data, v.code, v.target) for v in values],
                                         [(None, "timeout", "GamePC")] * 8)
                        cleanup_end = time.monotonic() + grace
                        self.assertTrue(await asyncio.to_thread(slow.all_finished.wait, grace),
                                        "底层慢连接未在清理宽限内结束")
                        self.assertTrue(await asyncio.to_thread(
                            wait_for_workers, max(0, cleanup_end - time.monotonic())),
                            "工作槽未在清理宽限内全部归还")
                    finally:
                        for task in tasks:
                            if not task.done():
                                task.cancel()
                        await asyncio.gather(*tasks, return_exceptions=True)
                        print("drip stages round", iteration + 1, "count,min_ms,max_ms",
                              stage_summary(events[event_index:], start),
                              "received", slow.started_count, "finished", slow.finished_count,
                              "peak_active", slow.peak_active)
                    elapsed = time.monotonic() - start
                    self.assertLess(elapsed, budget + grace + 0.5)
                    self.write_profiles({"GamePC": {"url": url_for(normal), "token": "test-A"}})
                    self.assertIsNone((await connection.query_health("GamePC"))[1])
                    self.assertEqual(len(normal.seen), iteration + 1)
                    self.assertLess(time.monotonic() - start, 4,
                                    "正常请求必须在慢端自然结束前完成")
                    print("drip slots round", iteration + 1, "budget", budget,
                          "grace", grace, "finished_seconds", round(elapsed, 3),
                          "normal_requests", len(normal.seen))

        try:
            asyncio.run(exercise())
        finally:
            slow.all_finished.wait(5)

    def test_drip_headers_and_403_are_bounded(self):
        for mode in ("headers", "403"):
            with self.subTest(mode=mode):
                slow = self.stack.enter_context(serving(drip_server(1, mode)))
                self.write_profiles({"GamePC": {"url": url_for(slow), "token": "test-A"}})
                async def exercise():
                    with patch.object(connection, "HEALTH_TIMEOUT", 0.5):
                        task = asyncio.create_task(connection.query_health("GamePC"))
                        self.assertTrue(await asyncio.to_thread(slow.all_started.wait, 2))
                        value = await task
                        self.assertEqual((value.data, value.code), (None, "timeout"))
                        self.assertTrue(await asyncio.to_thread(slow.all_finished.wait, 1))
                try:
                    asyncio.run(exercise())
                finally:
                    slow.all_finished.wait(5)

    def test_drip_cancellation_releases_workers(self):
        slow = self.stack.enter_context(serving(drip_server(8)))
        normal = self.stack.enter_context(serving(fixture_server()))
        self.write_profiles({"GamePC": {"url": url_for(slow), "token": "test-A"}})

        async def exercise():
            tasks = [asyncio.create_task(connection.query_health("GamePC")) for _ in range(8)]
            self.assertTrue(await asyncio.to_thread(slow.all_started.wait, 2))
            start = time.monotonic()
            for task in tasks:
                task.cancel()
            values = await asyncio.gather(*tasks, return_exceptions=True)
            self.assertTrue(all(isinstance(value, asyncio.CancelledError) for value in values))
            self.assertTrue(await asyncio.to_thread(slow.all_finished.wait, 1))
            self.assertTrue(await asyncio.to_thread(wait_for_workers, 1))
            self.write_profiles({"GamePC": {"url": url_for(normal), "token": "test-A"}})
            self.assertIsNone((await connection.query_health("GamePC"))[1])
            self.assertEqual(len(normal.seen), 1)
            print("cancel cleanup_seconds", round(time.monotonic() - start, 3))

        try:
            asyncio.run(exercise())
        finally:
            slow.all_finished.wait(5)

    @unittest.skipUnless(HAS_CRYPTO, "requires optional cryptography for a temporary TLS certificate")
    def test_https_strict_request_and_deadline(self):
        from datetime import datetime, timedelta, timezone
        import ipaddress
        import ssl
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID

        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
        now = datetime.now(timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                .public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - timedelta(minutes=1))
                .not_valid_after(now + timedelta(minutes=5))
                .add_extension(x509.SubjectAlternativeName([
                    x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
                    x509.IPAddress(ipaddress.ip_address("::ffff:127.0.0.1"))]), critical=False)
                .sign(key, hashes.SHA256()))
        cert_path, key_path = self.path.parent / "test-cert.pem", self.path.parent / "test-key.pem"
        cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        server = fixture_server()
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert_path, key_path)
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        self.stack.enter_context(serving(server))
        self.write_profiles({"GamePC": {"url": url_for(server).replace("http:", "https:"),
                                        "token": "test-A"}})
        trust = ssl.create_default_context(cafile=str(cert_path))
        with patch.object(ssl, "_create_default_https_context", return_value=trust):
            self.assertIsNone(self.query()[1])
            mapped_url = f"https://[::ffff:127.0.0.1]:{server.server_address[1]}"
            self.write_profiles({"GamePC": {"url": mapped_url, "token": "test-A"}})
            self.assertIsNone(self.query()[1])
            self.assertEqual(server.hosts_seen[-1], mapped_url.removeprefix("https://"))
        # The default context must still reject the self-signed certificate.
        self.assertEqual(self.query()[1], "connection_error")
        self.write_profiles({"GamePC": {"url": url_for(server).replace("http:", "https:"),
                                        "token": "test-A"}})
        with patch.object(ssl, "_create_default_https_context", return_value=trust):
            server.mode = "slow"
            async def exercise():
                with patch.object(connection, "HEALTH_TIMEOUT", 0.5):
                    task = asyncio.create_task(connection.query_health("GamePC"))
                    self.assertTrue(await asyncio.to_thread(server.started.wait, 2))
                    value = await task
                    self.assertEqual((value.data, value.code), (None, "timeout"))
            server.started.clear()
            try:
                asyncio.run(exercise())
            finally:
                server.release.set()

    @unittest.skipUnless(HAS_MCP, "requires the optional MCP SDK")
    def test_stdio_credential_reflection_is_absent_from_both_streams(self):
        server = self.stack.enter_context(serving(fixture_server()))
        token = "PRIVATE_STDIO_CREDENTIAL_83"
        url = url_for(server)
        self.write_profiles({"GamePC": {"url": url, "token": token}})
        with stdio_probe(self.env) as (process, send, receive, lines, stderr):
            for index, field in enumerate(("host", "user", "platform"), 2):
                previous = server.payload["data"][field]
                previous_platform = server.payload["platform"]
                server.payload["data"][field] = "prefix " + token + " " + url
                if field == "platform":
                    server.payload["platform"] = server.payload["data"][field]
                send("tools/call", {"name": "remote_health", "arguments": {}}, index)
                result = receive(index)["result"]
                self.assertTrue(result["isError"])
                self.assertEqual(result["structuredContent"]["error_code"], "remote_error")
                self.assertIsNone(result["structuredContent"]["data"])
                self.assertEqual(json.loads(result["content"][0]["text"]), result["structuredContent"])
                server.payload["data"][field] = previous
                server.payload["platform"] = previous_platform
            send("tools/call", {"name": "remote_health", "arguments": {}}, 5)
            self.assertFalse(receive(5)["result"]["isError"])
            process.stdin.close()
            self.assertEqual(process.wait(timeout=5), 0)
            stderr.seek(0)
            output = "".join(lines) + stderr.read()
            self.assertNotIn(token, output)
            self.assertNotIn(url, output)

    @unittest.skipUnless(HAS_MCP, "requires the optional MCP SDK")
    def test_stdio_eof_with_active_requests_exits(self):
        slow = self.stack.enter_context(serving(drip_server(8)))
        self.write_profiles({"GamePC": {"url": url_for(slow), "token": "test-A"}})
        try:
            with stdio_probe(self.env) as (process, send, receive, lines, stderr):
                for request_id in range(2, 10):
                    send("tools/call", {"name": "remote_health", "arguments": {}}, request_id)
                self.assertTrue(slow.all_started.wait(3))
                start = time.monotonic()
                process.stdin.close()
                self.assertEqual(process.wait(timeout=3), 0)
                self.assertTrue(slow.all_finished.wait(1))
                print("stdio EOF cleanup_seconds", round(time.monotonic() - start, 3))
        finally:
            slow.all_finished.wait(5)

    @unittest.skipUnless(HAS_MCP, "requires the optional MCP SDK")
    def test_tool_rejects_before_reading_configuration(self):
        from remotectl.controller.mcp_server import tools
        from mcp.shared.exceptions import MCPError

        async def exercise():
            for arguments in ({"target": "PRIVATE_MARKER"}, {"url": "PRIVATE_MARKER"},
                              {"token": "PRIVATE_MARKER"}, {"action": "PRIVATE_MARKER"},
                              [], False, "", 0):
                result = await tools.call("GamePC", "remote_health", arguments)
                self.assertTrue(result.is_error)
                self.assertEqual(result.structured_content["error_code"], "bad_request")
                self.assertNotIn("PRIVATE_MARKER", result.model_dump_json())
            with self.assertRaises(MCPError) as caught:
                await tools.call("GamePC", "PRIVATE_MARKER", {})
            self.assertNotIn("PRIVATE_MARKER", str(caught.exception))

        with patch.object(session, "get_named_connection") as read, \
                patch.object(RemoteClient, "health_once") as request:
            asyncio.run(exercise())
            read.assert_not_called()
            request.assert_not_called()

    @unittest.skipUnless(HAS_MCP, "requires the optional MCP SDK")
    def test_sdk_stdio_two_agents_update_delete_restore(self):
        from mcp import Client, StdioServerParameters

        a = self.stack.enter_context(serving(counted_agent("test-A")))
        b = self.stack.enter_context(serving(counted_agent("test-B")))
        profile_a = {"url": url_for(a), "token": "test-A"}
        profile_b = {"url": url_for(b), "token": "test-B"}
        office = {"url": url_for(b), "token": "test-B"}
        self.write_profiles({"GamePC": profile_a, "OfficePC": office})
        params = StdioServerParameters(command=sys.executable,
            args=["-m", "remotectl", "mcp", "--profile", "GamePC"],
            cwd=ROOT, env=self.env)

        async def exercise():
            async with Client(params) as client:
                self.assertEqual([t.name for t in (await client.list_tools()).tools],
                                 ["remote_health"])
                async def call(expected):
                    result = await client.call_tool("remote_health", {})
                    value = result.structured_content
                    self.assertEqual(json.loads(result.content[0].text), value)
                    self.assertEqual(len(result.content), 1)
                    self.assertEqual(result.is_error, not value["ok"])
                    self.assertEqual(value["target"], None if expected == "no_session" else "GamePC")
                    self.assertEqual(value["action"], "health")
                    self.assertIs(type(value["elapsed_ms"]), int)
                    self.assertGreaterEqual(value["elapsed_ms"], 0)
                    self.assertEqual(value["error_code"], expected)
                    self.assertEqual(set(value), {"ok", "target", "action", "data",
                                                   "elapsed_ms", "error_code", "error"})
                    if expected is None:
                        self.assertEqual(set(value["data"]), {"host", "user", "platform"})
                    else:
                        self.assertIsNone(value["data"])
                    return value

                await call(None)
                self.assertEqual((len(a.requests_seen), len(b.requests_seen)), (1, 0))
                self.assertEqual(a.last_body, {"action": "health", "args": {}})
                self.write_profiles({"GamePC": profile_b, "OfficePC": office})
                await call(None)
                self.assertEqual((len(a.requests_seen), len(b.requests_seen)), (1, 1))
                self.write_profiles({"OfficePC": office})
                await call("no_session")
                self.assertEqual((len(a.requests_seen), len(b.requests_seen)), (1, 1))
                self.write_profiles({"GamePC": profile_a, "OfficePC": office})
                await call(None)
                self.assertEqual((len(a.requests_seen), len(b.requests_seen)), (2, 1))
                self.write_profiles({"GamePC": {**profile_a, "token": "test-wrong"}})
                await call("unauthorized")
                self.assertEqual(a.requests_seen[-1], ("/exec", False))
                self.write_profiles({"GamePC": profile_a})
                await call(None)
                self.assertEqual(a.requests_seen, [("/exec", True), ("/exec", True),
                                                   ("/exec", False), ("/exec", True)])
                self.assertEqual(b.requests_seen, [("/exec", True)])
                self.assertEqual([t.name for t in (await client.list_tools()).tools],
                                 ["remote_health"])

        asyncio.run(asyncio.wait_for(exercise(), 20))

    @unittest.skipUnless(HAS_MCP, "requires the optional MCP SDK")
    def test_stdio_ping_during_slow_request_and_redaction(self):
        from mcp import Client, StdioServerParameters
        from mcp.client.stdio import stdio_client

        slow = self.stack.enter_context(serving(fixture_server()))
        normal = self.stack.enter_context(serving(fixture_server()))
        normal.expected_token = "test-B"
        slow.payload["data"]["host"] = "TEST-A-HOST"
        normal.payload["data"]["host"] = "TEST-B-HOST"
        slow.mode = "slow"
        self.write_profiles({"GamePC": {"url": url_for(slow), "token": "test-A"}})
        params = StdioServerParameters(command=sys.executable,
            args=["-m", "remotectl", "mcp", "--profile", "GamePC"],
            cwd=ROOT, env=self.env)

        async def exercise():
            async with Client(stdio_client(params, errlog=stderr), mode="legacy") as client:
                task = asyncio.create_task(client.call_tool("remote_health", {}))
                self.assertTrue(await asyncio.to_thread(slow.started.wait, 3))
                await asyncio.wait_for(client.send_ping(), 2)
                self.assertFalse(task.done())
                self.write_profiles({"GamePC": {"url": url_for(normal), "token": "test-B"}})
                slow.release.set()
                response = await task
                self.assertEqual(response.structured_content["data"]["host"], "TEST-A-HOST")
                self.assertNotIn("PRIVATE_MARKER", response.model_dump_json())
                self.assertEqual(json.loads(response.content[0].text), response.structured_content)
                self.assertFalse(response.is_error)
                updated = await client.call_tool("remote_health", {})
                self.assertEqual(updated.structured_content["data"]["host"], "TEST-B-HOST")
                normal.mode = "invalid"
                failed = await client.call_tool("remote_health", {})
                self.assertTrue(failed.is_error)
                self.assertEqual(failed.structured_content["error_code"], "remote_error")
                self.assertNotIn("PRIVATE_MARKER", failed.model_dump_json())
                await client.send_ping()

        try:
            with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as stderr:
                asyncio.run(asyncio.wait_for(exercise(), 15))
                stderr.seek(0)
                self.assertNotIn("PRIVATE_MARKER", stderr.read())
        finally:
            slow.release.set()
        self.assertEqual(len(slow.seen), 1)
        self.assertEqual(len(normal.seen), 2)
        self.assertEqual(slow.auth_checks, [True])
        self.assertEqual(normal.auth_checks, [True, True])
