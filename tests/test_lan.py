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
                self.assertEqual([t.name for t in (await client.list_tools()).tools], ["remote_health"])
                result = await client.call_tool("remote_health", {})
                self.assertFalse(result.is_error)
                self.assertEqual(result.structured_content["data"]["host"], "TEST-B")
                self.assertNotIn(token, result.model_dump_json())
        asyncio.run(asyncio.wait_for(exercise(), 20))
