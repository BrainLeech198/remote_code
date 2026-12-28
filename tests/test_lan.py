"""LAN integration tests bind only loopback through the internal server fixture."""

import asyncio
import base64
from contextlib import ExitStack
import importlib.util
import os
from pathlib import Path
import socket
import ssl
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from remotectl.agent.lan import Pairing, Server, Service
from remotectl.core import lan
from remotectl.controller.lan import Controller
from remotectl.controller.mcp_server import connection


class LanTests(unittest.TestCase):
    def setUp(self):
        self.stack = self.enterContext(ExitStack())
        self.home = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.stack.enter_context(patch.object(Path, "home", return_value=self.home))
        self.stack.enter_context(patch("platform.node", return_value="TEST-B"))
        self.stack.enter_context(patch("platform.system", return_value="Windows"))
        self.stack.enter_context(patch("getpass.getuser", return_value="TEST-USER"))

    def server(self):
        der, key = lan.certificate("127.0.0.1")
        server = Server(("127.0.0.1", 0), lan.server_context(der, key))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.stack.callback(thread.join, 5)
        self.stack.callback(server.stop)
        return server, der

    def test_private_addresses_only(self):
        for address in ("10.1.2.3", "172.16.0.1", "192.168.1.2"):
            self.assertEqual(lan.private_ip(address), address)
        for address in ("127.0.0.1", "0.0.0.0", "8.8.8.8", "::1", "169.254.1.1"):
            with self.assertRaises(ValueError):
                lan.private_ip(address)

    def test_binding_selection_and_change(self):
        service = Service()
        server = Mock()
        with patch.object(lan, "interfaces", return_value=[("TEST-NIC", "192.168.1.2")]) as interfaces, \
             patch.object(lan, "certificate", return_value=(b"cert", b"key")), \
             patch.object(lan, "server_context", return_value="context"), \
             patch("remotectl.agent.lan.Server", return_value=server) as create, \
             patch("remotectl.agent.lan.threading.Thread") as thread:
            create.assert_not_called()
            with self.assertRaises(ValueError):
                service.start("other", "192.168.1.2", 8765)
            create.assert_not_called()
            service.start("TEST-NIC", "192.168.1.2", 8765)
            create.assert_called_once_with(("192.168.1.2", 8765), "context")
            thread.return_value.start.assert_called_once()
            interfaces.return_value = []
            self.assertFalse(service.check_binding())
            server.stop.assert_called_once()
            thread.return_value.join.assert_called_once()
            self.assertIsNone(service.server)

    def test_pair_rate_and_pending_limits(self):
        p = Pairing()
        for _ in range(4):
            p.begin()
        with self.assertRaises(ValueError):
            p.begin()
        p.pending.clear()
        for _ in range(8):
            p.begin()
            p.pending.clear()
        with self.assertRaises(ValueError):
            p.begin()

    def test_unclaimed_approval_expires_with_request_but_claimed_session_survives(self):
        for claimed in (False, True):
            with self.subTest(claimed=claimed):
                pairing = Pairing()
                request = pairing.begin("Desk")
                deadline = pairing.pending[request["id"]]["expires"]
                pairing.decide(request["id"], request["code"], True, remote_control=True)
                token = pairing.token
                if claimed:
                    pairing.claim(request["id"], request["secret"])
                with patch("remotectl.agent.lan.time.time", return_value=deadline):
                    self.assertEqual(pairing.authorized(token), claimed)
                    self.assertEqual(pairing.remote_control, claimed)
                    if not claimed:
                        with self.assertRaises(ValueError):
                            pairing.claim(request["id"], request["secret"])
                        self.assertIsNone(pairing.partner_name)
                        self.assertIsNone(pairing.token)
                        self.assertNotEqual(request["id"], pairing.begin("Next")["id"])

    def test_expired_session_clears_token_and_allows_repair(self):
        p = Pairing()
        first = p.begin("synthetic")
        p.decide(first["id"], first["code"], True)
        old_token = p.claim(first["id"], first["secret"])["token"]
        p.expires = time.time() - 1
        self.assertFalse(p.authorized(old_token))
        self.assertIsNone(p.token)
        self.assertIsNone(p.project_access)
        second = p.begin("synthetic-again")
        self.assertNotEqual(first["id"], second["id"])

    def test_pairing_rejection_expiry_replay_and_concurrency(self):
        p = Pairing()
        first = p.begin()
        with self.assertRaises(ValueError):
            p.decide(first["id"], "wrong", True)
        p.decide(first["id"], first["code"], False)
        self.assertEqual(p.claim(first["id"], first["secret"])["state"], "rejected")
        with self.assertRaises(ValueError):
            p.claim(first["id"], first["secret"])
        a, b = p.begin(), p.begin()
        p.decide(a["id"], a["code"], True)
        self.assertEqual(p.claim(b["id"], b["secret"])["state"], "rejected")
        with self.assertRaises(ValueError):
            p.claim(a["id"], "wrong")
        token = p.claim(a["id"], a["secret"])["token"]
        self.assertTrue(p.authorized(token))
        with self.assertRaises(ValueError):
            p.claim(a["id"], a["secret"])
        p.revoke()
        self.assertFalse(p.authorized(token))
        p = Pairing()
        a = p.begin()
        p.pending[a["id"]]["expires"] = time.time() - 1
        with self.assertRaises(ValueError):
            p.claim(a["id"], a["secret"])

    @unittest.skipUnless(os.name == "nt", "DPAPI")
    def test_source_bound_session(self):
        from remotectl.controller.monitor import Monitor
        server, der = self.server()
        source = "127.0.0.2"
        with patch.object(lan, "private_ip", side_effect=lambda ip: ip):
            controller = Controller(source)
            controller.confirm(controller.inspect(*server.server_address))
            code = controller.begin("local")
            server.pairing.decide(controller.pending["id"], code, True)
            controller.claim("bound")
            self.assertEqual(lan.load_record("bound")["source_ip"], source)
            Monitor("bound").probe()
            self.assertEqual(server.pairing.metrics.peer, source)
            self.assertTrue(Controller().disconnect("bound"))
            self.assertFalse(server.pairing.active)
        with patch.object(socket, "create_connection", side_effect=OSError("missing address")) as dial:
            with self.assertRaises(OSError):
                lan.request(*server.server_address, der, "/lan/health", source_ip="192.168.1.3")
            self.assertEqual(dial.call_count, 1)
            self.assertEqual(dial.call_args.kwargs["source_address"], ("192.168.1.3", 0))

    def test_tls_pin_pair_health_revoke(self):
        server, der = self.server()
        port = server.server_address[1]
        ip = "127.0.0.1"
        with patch("urllib.request.getproxies", side_effect=AssertionError("proxy")):
            self.assertEqual(lan.candidate_certificate(ip, port), der)
            with self.assertRaises(ValueError):
                lan.request(ip, port, der, "/lan/health")
            pending = lan.request(ip, port, der, "/lan/pair")
            claim = {k: pending[k] for k in ("id", "secret")}
            self.assertEqual(lan.request(ip, port, der, "/lan/claim", claim)["state"], "pending")
            server.pairing.decide(pending["id"], pending["code"], True)
            token = lan.request(ip, port, der, "/lan/claim", claim)["token"]
            with self.assertRaises(ValueError):
                lan.request(ip, port, der, "/lan/claim", claim)
            for path in ("/exec", "/action", "/batch", "/ping", "/lan/health"):
                with self.assertRaises(ValueError):
                    lan.request(ip, port, der, path, {"action": "exec"}, token)
            with self.assertRaises(ValueError):
                lan.request(ip, port, der, "/lan/health", token="wrong")
            result = lan.request(ip, port, der, "/lan/health", token=token)
            self.assertEqual(result["data"]["host"], "TEST-B")
            lan.request(ip, port, der, "/lan/revoke", token=token)
            with self.assertRaises(ValueError):
                lan.request(ip, port, der, "/lan/health", token=token)

    def test_registered_app_status_over_tls(self):
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from remotectl.controller.mcp_server import tools

        class DemoHealth(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path != "/api/health":
                    self.send_error(404)
                    return
                raw = b'{"status":"ok","private":"local-only"}'
                self.send_response(200)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *args):
                pass

        with HTTPServer(("127.0.0.1", 0), DemoHealth) as demo:
            demo_thread = threading.Thread(target=demo.serve_forever, daemon=True)
            demo_thread.start()
            try:
                server, der = self.server()
                pair = server.pairing
                pending = pair.begin()
                pair.decide(pending["id"], pending["code"], True)
                record = dict(ip="127.0.0.1", port=server.server_address[1],
                              der=base64.b64encode(der).decode(), token=pair.token)

                def call(args=None):
                    with patch.object(lan, "load_record", return_value=record):
                        return asyncio.run(tools.call(
                            "demo", "remote_app_status", args, lan_mode=True)).structured_content

                self.assertFalse(call()["ok"])
                pair.diagnostic_app = ("Demo", demo.server_port)
                self.assertFalse(call({"port": 1})["ok"])
                self.assertEqual(call()["data"], {"name": "Demo", "state": "ready"})
                pair.diagnostic_app = None
                self.assertFalse(call()["ok"])
                pair.diagnostic_app = ("Demo", demo.server_port)
                pair.revoke()
                self.assertIsNone(pair.diagnostic_app)
                self.assertFalse(call()["ok"])
            finally:
                demo.shutdown()
                demo_thread.join()
        from remotectl.agent.app_status import probe
        self.assertEqual(probe(demo.server_port), "unreachable")

    def test_project_read_only_bounds_and_audit(self):
        from remotectl.agent.project_readonly import ProjectReadOnly

        root = self.home / "project"
        root.mkdir()
        (root / "build-info.json").write_text('{"version":"demo-1"}', encoding="utf-8")
        (root / "start.log").write_text("old line\nFAULT: synthetic startup failure\n", encoding="utf-8")
        (root / ".env").write_text("DEMO_SECRET=hidden", encoding="utf-8")
        (root / "credentials.pem").write_text("synthetic-key", encoding="utf-8")
        (root / "nested").mkdir()
        (root / "nested" / "config.json").write_text('{"mode":"offline"}', encoding="utf-8")
        grant = ProjectReadOnly(root)

        for invalid in ("start.log:secret", "start.log.", "start.log ", "nested./file"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                grant._path(invalid)

        page = grant.list(".", 0, 100)
        names = {item["name"] for item in page["entries"]}
        self.assertIn("build-info.json", names)
        self.assertIn("nested", names)
        self.assertNotIn(".env", names)
        self.assertNotIn("credentials.pem", names)
        self.assertIn("FAULT: synthetic startup failure", grant.read("start.log", 40)["text"])
        self.assertEqual(grant.read("nested/config.json", 1024)["text"], '{"mode":"offline"}')
        with self.assertRaises(ValueError):
            grant.read("../outside.txt", 100)
        with self.assertRaises(ValueError):
            grant.read(str(root / "start.log"), 100)
        with self.assertRaises(ValueError):
            grant.read(".env", 100)

        outside = self.home / "outside"
        outside.mkdir()
        (outside / "secret.txt").write_text("outside-data", encoding="utf-8")
        link = root / "external"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except OSError:
            link = None
        if link is not None:
            with self.assertRaises(ValueError):
                grant.list("external", 0, 100)

        grant.set_paused(True)
        with self.assertRaises(ValueError):
            grant.read("start.log", 100)
        grant.set_paused(False)
        events = grant.audit()
        self.assertTrue(any(event["result"] == "denied" for event in events))

    def test_project_read_only_mcp_over_tls_and_revoke(self):
        from remotectl.agent.project_readonly import ProjectReadOnly
        from remotectl.controller.mcp_server import tools

        root = self.home / "approved-project"
        root.mkdir()
        (root / "deploy.json").write_text('{"version":"v-final"}', encoding="utf-8")
        (root / "startup.log").write_text("FAULT at HOME reference setup", encoding="utf-8")
        server, der = self.server()
        pairing = server.pairing
        request = pairing.begin("Robot dev session")
        pairing.decide(request["id"], request["code"], True)
        record = dict(ip="127.0.0.1", port=server.server_address[1],
                      der=base64.b64encode(der).decode(), token=pairing.token)

        async def call(name, args=None):
            return (await tools.call("test", name, args, lan_mode=True)).structured_content

        with patch.object(lan, "load_record", return_value=record):
            unopened = asyncio.run(call("remote_project_info"))
            self.assertFalse(unopened["ok"])
            self.assertEqual(unopened["error_code"], "unauthorized")
            pairing.project_access = ProjectReadOnly(root)
            pairing.project_access.diagnostic_app = ("Demo app", 1)
            info = asyncio.run(call("remote_project_info"))["data"]
            self.assertEqual(info["project"], root.name)
            listed = asyncio.run(call("remote_project_list", {
                "path": ".", "offset": 0, "limit": 100
            }))["data"]
            self.assertEqual({item["name"] for item in listed["entries"]},
                             {"deploy.json", "startup.log"})
            read = asyncio.run(call("remote_project_read", {
                "path": "startup.log", "tail_bytes": 1024
            }))["data"]
            self.assertIn("FAULT at HOME", read["text"])
            before = len(pairing.project_access.audit())
            denied = asyncio.run(call("remote_project_read", {
                "path": "../outside.txt", "tail_bytes": 100
            }))
            self.assertEqual(denied["error_code"], "out_of_scope")
            self.assertEqual(len(pairing.project_access.audit()), before + 1)
            invalid = asyncio.run(call("remote_project_read", {
                "path": "startup.log:stream", "tail_bytes": 100
            }))
            self.assertEqual(invalid["error_code"], "invalid_path")
            with patch("remotectl.agent.app_status.probe", return_value="ready"):
                app = asyncio.run(call("remote_project_app_status"))["data"]
            self.assertEqual(app, {"name": "Demo app", "state": "ready"})
            with patch("remotectl.agent.lan.run_check", return_value={"state": "finished", "exit_code": 0, "stdout": "test", "stderr": ""}):
                check = asyncio.run(call("remote_project_shell_check", {"shell": "cmd"}))
            self.assertEqual(check["data"]["stdout"], "test")
            self.assertEqual(asyncio.run(call("remote_project_audit"))["data"]["events"][-1]["action"],
                             "shell_check")
            pairing.project_access.set_paused(True)
            self.assertTrue(asyncio.run(call("remote_project_info"))["data"]["paused"])
            paused = asyncio.run(call("remote_project_read", {
                "path": "startup.log", "tail_bytes": 1024
            }))
            self.assertFalse(paused["ok"])
            self.assertEqual(paused["error_code"], "paused")
            self.assertEqual(asyncio.run(call("remote_project_shell_check", {"shell": "cmd"}))["error_code"], "paused")
            pairing.project_access.set_paused(False)
            self.assertIn("FAULT", asyncio.run(call("remote_project_read", {
                "path": "startup.log", "tail_bytes": 1024
            }))["data"]["text"])
            pairing.expires = time.time() - 1
            expired = asyncio.run(call("remote_project_info"))
            self.assertEqual(expired["error_code"], "expired")
            pairing.revoke()
            self.assertFalse(asyncio.run(call("remote_project_info"))["ok"])
        with patch.object(lan, "load_record", side_effect=ValueError("LAN 会话已过期")):
            self.assertEqual(asyncio.run(call("remote_project_info"))["error_code"], "expired")
        with patch.object(lan, "load_record", side_effect=OSError("synthetic offline")):
            self.assertEqual(asyncio.run(call("remote_project_info"))["error_code"],
                             "connection_unavailable")

    @unittest.skipUnless(os.name == "nt", "Windows native handle API required")
    def test_windows_relative_handles_pin_parent_during_rename(self):
        from remotectl.agent import windows_secure
        from remotectl.agent.project_readonly import ProjectReadOnly

        root = self.home / "pinned-project"
        original = root / "parent" / "child"
        moved_out = self.home / "moved-out-parent"
        original.mkdir(parents=True)
        (original / "marker.txt").write_text("inside-object", encoding="utf-8")
        grant = ProjectReadOnly(root)
        real_open = windows_secure._open_relative
        swapped = False

        def interpose(parent_handle, name, directory):
            nonlocal swapped
            handle = real_open(parent_handle, name, directory)
            if name == "parent" and not swapped:
                swapped = True
                with self.assertRaises(OSError):
                    (root / "parent").rename(moved_out)
            return handle

        with patch.object(windows_secure, "_open_relative", side_effect=interpose):
            result = grant.read("parent/child/marker.txt", 100)
        self.assertTrue(swapped)
        self.assertEqual(result["text"], "inside-object")
        aliases = ("parent/marker.txt:stream", "parent./marker.txt", "parent /marker.txt")
        for alias in aliases:
            with self.subTest(alias=alias), self.assertRaises(ValueError) as rejected:
                grant.read(alias, 100)
            self.assertEqual(rejected.exception.code, "invalid_path")
        self.assertEqual(grant.audit()[-1]["result"], "denied")
        self.assertTrue(any(event["result"] == "ok" for event in grant.audit()))
        grant.close()

    @unittest.skipUnless(os.name == "nt", "Windows native handle API required")
    def test_windows_reparse_component_is_rejected(self):
        from remotectl.agent.project_readonly import ProjectReadOnly

        root = self.home / "reparse-project"
        root.mkdir()
        outside = self.home / "outside-native"
        outside.mkdir()
        (outside / "marker.txt").write_text("outside-object", encoding="utf-8")
        link = root / "linked"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except OSError:
            import subprocess
            result = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J",
                                     str(link), str(outside)], capture_output=True, text=True)
            if result.returncode:
                self.skipTest("junction creation unavailable in test environment")
        grant = ProjectReadOnly(root)
        with self.assertRaises(ValueError):
            grant.read("linked/marker.txt", 100)
        grant.close()

    def test_pause_waits_for_committed_project_response(self):
        from remotectl.agent import lan as agent_lan
        from remotectl.agent.project_readonly import ProjectReadOnly

        root = self.home / "pause-project"
        root.mkdir()
        (root / "marker.txt").write_text("synthetic-response", encoding="utf-8")
        server, der = self.server()
        pairing = server.pairing
        pending = pairing.begin("synthetic")
        pairing.decide(pending["id"], pending["code"], True)
        token = pairing.claim(pending["id"], pending["secret"])["token"]
        grant = ProjectReadOnly(root)
        grant.lock = pairing.lock
        pairing.project_access = grant
        headers_sent = threading.Event()
        allow_write = threading.Event()
        pause_started = threading.Event()
        pause_done = threading.Event()
        original_end_headers = agent_lan.Handler.end_headers

        def blocked_end_headers(handler):
            original_end_headers(handler)
            headers_sent.set()
            self.assertTrue(allow_write.wait(5))

        result_box = {}

        def request():
            try:
                result_box["value"] = lan.request(
                    "127.0.0.1", server.server_address[1], der, "/lan/project-read",
                    {"action": "read", "path": "marker.txt", "tail_bytes": 100}, token)
            except Exception as error:
                result_box["error"] = error

        def pause():
            pause_started.set()
            with pairing.lock:
                grant.set_paused(True)
            pause_done.set()

        with patch.object(agent_lan.Handler, "end_headers", blocked_end_headers):
            request_thread = threading.Thread(target=request)
            request_thread.start()
            self.assertTrue(headers_sent.wait(5))
            pause_thread = threading.Thread(target=pause)
            pause_thread.start()
            self.assertTrue(pause_started.wait(5))
            self.assertFalse(pause_done.is_set())
            allow_write.set()
            request_thread.join(5)
            pause_thread.join(5)
        self.assertFalse(request_thread.is_alive())
        self.assertFalse(pause_thread.is_alive())
        self.assertEqual(result_box["value"]["text"], "synthetic-response")
        self.assertTrue(grant.paused)
        with self.assertRaises(lan.LanRequestError) as denied:
            lan.request("127.0.0.1", server.server_address[1], der, "/lan/project-read",
                        {"action": "read", "path": "marker.txt", "tail_bytes": 100}, token)
        self.assertEqual(denied.exception.code, "paused")

    @unittest.skipUnless(os.name == "nt", "Windows shells required")
    def test_registered_project_task_runs_in_selected_directory(self):
        from remotectl.agent.project_task import ProjectTask
        from remotectl.controller.mcp_server.tools import _project_task_request

        directory = self.home / "project with spaces"
        directory.mkdir()
        (directory / "marker.txt").write_text("project-marker", encoding="ascii")
        server, der = self.server()
        pairing = server.pairing
        pending = pairing.begin()
        pairing.decide(pending["id"], pending["code"], True)
        record = dict(ip="127.0.0.1", port=server.server_address[1],
                      der=base64.b64encode(der).decode(), token=pairing.token)
        with patch.object(lan, "load_record", return_value=record):
            with self.assertRaises(ValueError):
                _project_task_request("test", {"name": "project-check"})
            for shell, command in (
                ("cmd", "type marker.txt & echo test-error 1>&2 & exit /b 7"),
                ("powershell", "Get-Content marker.txt; [Console]::Error.WriteLine('test-error'); exit 7"),
            ):
                with self.subTest(shell=shell):
                    pairing.project_task = ProjectTask("project-check", directory, shell, command)
                    self.assertEqual(_project_task_request("test", {})["shell"], shell)
                    with self.assertRaises(ValueError):
                        _project_task_request("test", {"name": "project-check", "command": "ver"})
                    actual = _project_task_request("test", {"name": "project-check"})
                    self.assertEqual(actual["exit_code"], 7)
                    self.assertIn("project-marker", actual["stdout"])
                    self.assertIn("test-error", actual["stderr"])
            pairing.revoke()
            with self.assertRaises(ValueError):
                _project_task_request("test", {"name": "project-check"})

    def test_shell_check_requires_local_enable_and_fixed_input(self):
        from remotectl.agent.command_check import run_check
        from remotectl.controller.mcp_server.tools import _shell_check_request

        server, der = self.server()
        pairing = server.pairing
        pending = pairing.begin()
        pairing.decide(pending["id"], pending["code"], True)
        record = dict(ip="127.0.0.1", port=server.server_address[1],
                      der=base64.b64encode(der).decode(), token=pairing.token)
        with patch.object(lan, "load_record", return_value=record):
            with self.assertRaises(ValueError):
                _shell_check_request("test", {"shell": "cmd"})
            pairing.shell_checks = object()
            for shell in ("cmd", "powershell", "bash"):
                with self.subTest(shell=shell):
                    actual = _shell_check_request("test", {"shell": shell})
                    self.assertEqual(actual, run_check(shell))
                    self.assertIn(actual["state"], ("finished", "unavailable"))
                    if actual["state"] == "finished":
                        self.assertEqual(actual["exit_code"], 0)
                        self.assertTrue(actual["stdout"])
            with self.assertRaises(ValueError):
                _shell_check_request("test", {"shell": "cmd", "command": "ver"})
            pairing.shell_checks = None
            with self.assertRaises(ValueError):
                _shell_check_request("test", {"shell": "cmd"})
            pairing.shell_checks = object()
            pairing.revoke()
            self.assertIsNone(pairing.shell_checks)
            with self.assertRaises(ValueError):
                _shell_check_request("test", {"shell": "cmd"})

    def test_desktop_pairing_uses_selected_request_without_typing(self):
        from types import SimpleNamespace
        from remotectl.lan_app import LanPage
        pairing = Pairing()
        request = pairing.begin()
        server = SimpleNamespace(pairing=pairing)
        page = LanPage.__new__(LanPage)
        page.service = SimpleNamespace(server=server)
        page.pending = Mock()
        page.pending.selection.return_value = ("selected",)
        page.refresh_requests = Mock()
        page.pending_requests = {"selected": (server, request["id"], request["code"])}
        page.selected_request = page.pending_requests["selected"]
        page.pairing_scope = Mock()
        page.pairing_scope.get.return_value = "status"
        self.assertIsNone(pairing.token)
        page.decide(True)
        self.assertEqual(pairing.claim(request["id"], request["secret"])["state"], "approved")

    def test_test_window_screenshot_click_and_revoke(self):
        import tkinter as tk
        from types import SimpleNamespace
        from remotectl.lan_app import LanPage
        from remotectl.controller.mcp_server.tools import _window_request

        root = tk.Tk()
        self.addCleanup(root.destroy)
        page = LanPage.__new__(LanPage)
        page.frame = root
        server, der = self.server()
        page.service = SimpleNamespace(server=server)
        pair = server.pairing
        pending = pair.begin()
        pair.decide(pending["id"], pending["code"], True)
        record = dict(ip="127.0.0.1", port=server.server_address[1],
                      der=base64.b64encode(der).decode(), token=pair.token)
        page.open_control_test()
        root.update()

        def call(payload):
            from concurrent.futures import ThreadPoolExecutor
            with patch.object(lan, "load_record", return_value=record), ThreadPoolExecutor() as workers:
                future = workers.submit(_window_request, "test", payload)
                deadline = time.monotonic() + 5
                while not future.done() and time.monotonic() < deadline:
                    root.update()
                    time.sleep(.01)
                return future.result(timeout=1)

        before = call({})
        click = dict(x=160, y=90, frame=before["frame"])
        self.assertEqual(call(click), {"click_count": 1})
        with self.assertRaises(ValueError):
            call(click)
        after = call({})
        self.assertNotEqual(before["png"], after["png"])
        pair.revoke()
        with self.assertRaises(ValueError):
            call({})

    def test_file_review_over_tls(self):
        from remotectl.agent.shared_file import SharedFile
        from remotectl.controller.mcp_server import tools
        server, der = self.server()
        pair = server.pairing
        request = pair.begin()
        pair.decide(request["id"], request["code"], True)
        record = dict(ip="127.0.0.1", port=server.server_address[1],
                      der=base64.b64encode(der).decode(), token=pair.token)
        path = self.home / "sample.py"
        path.write_bytes(b"x = 1")

        def call(name="remote_read_file", **args):
            with patch.object(lan, "load_record", return_value=record):
                return asyncio.run(tools.call("demo", name, args, lan_mode=True)).structured_content

        self.assertFalse(call()["ok"])
        pair.shared_file = shared = SharedFile(path)
        snapshot = call()["data"]
        self.assertEqual(snapshot["text"], "x = 1")
        self.assertFalse(call(path="../other")["ok"])
        edit = dict(version=snapshot["version"], text="x = 2")
        self.assertTrue(call("remote_propose_edit", **edit)["ok"])
        self.assertEqual(path.read_bytes(), b"x = 1")
        self.assertIn("+x = 2", shared.diff())
        shared.apply()
        self.assertEqual(path.read_bytes(), b"x = 2")
        self.assertFalse(call("remote_propose_edit", **edit)["ok"])
        shared.request(dict(version=shared.version, text="x = 3"))
        path.write_bytes(b"local")
        with self.assertRaises(ValueError):
            shared.apply()
        pair.revoke()
        self.assertFalse(call()["ok"])

    def test_certificate_change_and_restart(self):
        first, old = self.server()
        second, new = self.server()
        self.assertNotEqual(old, new)
        with self.assertRaises(OSError):
            lan.request("127.0.0.1", second.server_address[1], old, "/lan/pair")
        self.assertEqual(second.pairing.visible(), [])
        a = first.pairing.begin()
        first.pairing.decide(a["id"], a["code"], True)
        token = first.pairing.claim(a["id"], a["secret"])["token"]
        self.assertFalse(second.pairing.authorized(token))
        first.pairing.revoke()
        self.assertFalse(first.pairing.authorized(token))

    def test_stop_revokes_and_closes_inflight_tls(self):
        server, der = self.server()
        port = server.server_address[1]
        pending = server.pairing.begin()
        server.pairing.decide(pending["id"], pending["code"], True)
        token = server.pairing.claim(pending["id"], pending["secret"])["token"]
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(cadata=ssl.DER_cert_to_PEM_cert(der))
        with socket.create_connection(("127.0.0.1", port), timeout=3) as raw:
            with context.wrap_socket(raw, server_hostname="127.0.0.1") as tls:
                tls.sendall(b"POST /lan/health HTTP/1.1\r\n")
                server.stop()
                self.assertFalse(server.pairing.authorized(token))
                try:
                    self.assertEqual(tls.recv(1), b"")
                except (OSError, ssl.SSLError):
                    pass
        with socket.socket() as probe:
            self.assertNotEqual(probe.connect_ex(("127.0.0.1", port)), 0)

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI required")
    def test_dpapi_and_controller_mcp(self):
        server, der = self.server()
        port = server.server_address[1]
        controller = Controller()
        # Only this internal fixture permits loopback. Production requires RFC1918.
        with patch.object(lan, "private_ip", side_effect=lambda ip: ip):
            digest = controller.inspect("127.0.0.1", port)
            with self.assertRaises(ValueError):
                controller.confirm("wrong")
            controller.confirm(digest)
            code = controller.begin()
            ident = server.pairing.visible()[0][0]
            server.pairing.decide(ident, code, True)
            self.assertEqual(controller.claim("GamePC-LAN"), "已保存")
            record = lan.load_record("GamePC-LAN")
            self.assertNotIn(record["token"].encode(), lan.record_path("GamePC-LAN").read_bytes())
            value = asyncio.run(connection.query_health("GamePC-LAN", lan_mode=True))
            self.assertIsNone(value.code)
            self.assertEqual(value.target, "GamePC-LAN")
            self.assertTrue(controller.disconnect("GamePC-LAN"))
            self.assertFalse(lan.record_path("GamePC-LAN").exists())
            self.assertEqual(asyncio.run(connection.query_health("GamePC-LAN", lan_mode=True)).code,
                             "no_session")

    @unittest.skipUnless(os.name == "nt" and importlib.util.find_spec("mcp"), "SDK and DPAPI required")
    def test_sdk_stdio_lan(self):
        import sys
        from mcp import Client, StdioServerParameters

        server, der = self.server()
        pending = server.pairing.begin()
        server.pairing.decide(pending["id"], pending["code"], True)
        token = server.pairing.claim(pending["id"], pending["secret"])["token"]
        record = dict(ip="127.0.0.1", port=server.server_address[1],
                      der=base64.b64encode(der).decode(), token=token, expires=time.time()+60)
        lan.save_record("GamePC-LAN", record)
        env = {k: v for k, v in os.environ.items()
               if not k.upper().startswith(("REMOTE_", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"))}
        env.update(HOME=str(self.home), USERPROFILE=str(self.home))
        code = ("from remotectl.core import lan; lan.private_ip=lambda x:x; "
                "from remotectl.controller.mcp_server.server import run_mcp; "
                "run_mcp('GamePC-LAN', True)")
        params = StdioServerParameters(command=sys.executable, args=["-B", "-c", code],
                                       env=env, cwd=Path(__file__).resolve().parents[1])
        async def exercise():
            async with Client(params) as client:
                self.assertEqual([t.name for t in (await client.list_tools()).tools],
                                 ["remote_health", "remote_read_file", "remote_propose_edit", "remote_app_status",
                                  "remote_test_screenshot", "remote_test_click", "remote_shell_check",
                                  "remote_project_task", "remote_run_project_task", "remote_project_info",
                                  "remote_project_list", "remote_project_read", "remote_project_app_status",
                                  "remote_project_shell_check", "remote_project_audit", "remote_exec",
                                  "remote_screenshot", "remote_click", "remote_type", "remote_key"])
                result = await client.call_tool("remote_health", {})
                self.assertFalse(result.is_error)
                self.assertEqual(result.structured_content["data"]["host"], "TEST-B")
                self.assertNotIn(token, result.model_dump_json())
                from remotectl.agent.shared_file import SharedFile
                sample = self.home / "example.py"
                sample.write_bytes(b"before")
                server.pairing.shared_file = SharedFile(sample)
                read = await client.call_tool("remote_read_file", {})
                version = read.structured_content["data"]["version"]
                proposal = await client.call_tool("remote_propose_edit",
                                                  {"version": version, "text": "after"})
                self.assertFalse(proposal.is_error)
                self.assertEqual(sample.read_bytes(), b"before")
                from remotectl.agent.project_readonly import ProjectReadOnly
                project = self.home / "stdio-project"
                project.mkdir()
                (project / "deploy.json").write_text('{"version":"offline-demo"}', encoding="utf-8")
                (project / "startup.log").write_text("FAULT: synthetic", encoding="utf-8")
                server.pairing.project_access = ProjectReadOnly(project)
                info = await client.call_tool("remote_project_info", {})
                self.assertEqual(info.structured_content["data"]["project"], "stdio-project")
                listing = await client.call_tool("remote_project_list", {
                    "path": ".", "offset": 0, "limit": 20
                })
                self.assertEqual(len(listing.structured_content["data"]["entries"]), 2)
                logs = await client.call_tool("remote_project_read", {
                    "path": "startup.log", "tail_bytes": 64
                })
                self.assertIn("FAULT: synthetic", logs.structured_content["data"]["text"])
                self.assertNotIn(token, logs.model_dump_json())
                server.pairing.revoke()
                self.assertTrue((await client.call_tool("remote_read_file", {})).is_error)
                self.assertTrue((await client.call_tool("remote_project_info", {})).is_error)
        asyncio.run(asyncio.wait_for(exercise(), 20))
