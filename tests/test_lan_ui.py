"""Synthetic discovery and LAN desktop contract tests. No multicast is sent."""

import socket
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from remotectl.core import lan
from remotectl.core.lan_discovery import Discovery, device_from_info
from remotectl.agent.lan import Server
from remotectl.controller.lan import Controller


def info(name=b"Desk", ip="192.168.1.2", port=8765):
    return SimpleNamespace(parsed_addresses=lambda: [ip], properties={b"name": name},
                           port=port, other_ttl=30)


class DesktopTests(unittest.TestCase):
    def test_candidate_validation_and_expiry(self):
        device = device_from_info("one", info(), now=10)
        self.assertEqual(device.expires, 40)
        self.assertIsNone(device_from_info("bad", info(ip="8.8.8.8")))
        self.assertIsNone(device_from_info("bad", info(name=b"\xff")))
        self.assertIsNone(device_from_info("bad", info(port=0)))
        discovery = Discovery()
        discovery.devices = {"one": device, "two": device_from_info("two", info(), now=20)}
        with patch("remotectl.core.lan_discovery.time.monotonic", return_value=45):
            self.assertEqual([d.key for d in discovery.snapshot()], ["two"])

    def test_discovery_lifecycle_and_duplicate_names(self):
        zc = Mock()
        zc.get_service_info.return_value = info()
        browser = Mock()
        module = SimpleNamespace(Zeroconf=Mock(return_value=zc), ServiceInfo=Mock(),
                                 ServiceBrowser=Mock(return_value=browser),
                                 IPVersion=SimpleNamespace(V4Only=4))
        with patch.dict("sys.modules", {"zeroconf": module}):
            discovery = Discovery()
            discovery.start("192.168.1.3", "Local", 8765)
            listener = module.ServiceBrowser.call_args.args[2]
            listener.add_service(zc, "type", "one")
            listener.add_service(zc, "type", "two")
            self.assertEqual(len(discovery.snapshot()), 2)
            listener.remove_service(zc, "type", "one")
            self.assertEqual([d.key for d in discovery.snapshot()], ["two"])
            discovery.stop()
            listener.add_service(zc, "type", "late")
            self.assertEqual(discovery.snapshot(), [])
            browser.cancel.assert_called_once()
            zc.unregister_service.assert_called_once()
            zc.close.assert_called_once()

    def test_existing_alias_rejected_before_claim(self):
        with tempfile.TemporaryDirectory() as home, patch.object(Path, "home", return_value=Path(home)):
            path = lan.record_path("same")
            path.parent.mkdir(parents=True)
            path.write_bytes(b"existing")
            c = Controller()
            c.pending = {"id": "test", "secret": "test"}
            c.approved = ("unused", 8765, b"unused")
            with patch.object(lan, "request") as request:
                with self.assertRaises(ValueError):
                    c.claim("same")
                request.assert_not_called()
            self.assertEqual(path.read_bytes(), b"existing")
            self.assertFalse(path.with_suffix(".lock").exists())

    def test_named_pair_requires_local_approval(self):
        der, key = lan.certificate("127.0.0.1")
        server = Server(("127.0.0.1", 0), lan.server_context(der, key))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            pending = lan.request("127.0.0.1", port, der, "/lan/pair", {"display_name": "Test A"})
            self.assertEqual(server.pairing.details()[0][2], "Test A")
            claim = {k: pending[k] for k in ("id", "secret")}
            self.assertEqual(lan.request("127.0.0.1", port, der, "/lan/claim", claim)["state"], "pending")
            server.pairing.decide(pending["id"], pending["code"], False)
            self.assertEqual(lan.request("127.0.0.1", port, der, "/lan/claim", claim)["state"], "rejected")
            with self.assertRaises(ValueError):
                lan.request("127.0.0.1", port, der, "/lan/pair", {"display_name": "x" * 65})
        finally:
            server.stop()
            thread.join(5)
