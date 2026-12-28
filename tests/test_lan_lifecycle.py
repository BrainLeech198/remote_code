"""Lifecycle fault injection using only a private loopback TLS fixture."""

import socket
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from remotectl.agent.lan import Service
from remotectl.core import lan
from remotectl.lan_app import LanPage
from remotectl.core.lan_discovery import Discovery


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        patch.object(lan, "private_ip", side_effect=lambda ip: ip).start()
        patch.object(lan, "interfaces", return_value=[("TEST", "127.0.0.1")]).start()
        self.page = LanPage.__new__(LanPage)
        self.page.service = Service()
        self.page.discovery = Mock()
        self.page.discovery.zc = self.page.discovery.worker = None
        self.page.discover = Mock()
        self.page.discover.get.return_value = True
        self.page.status = Mock()
        self.page.fingerprint = Mock()
        self.page.name = Mock()
        self.page.name.get.return_value = "TEST"
        self.page.port = Mock()
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            self.page.port.get.return_value = str(reservation.getsockname()[1])
        self.page.selected_interface = lambda: ("TEST", "127.0.0.1")
        self.page.valid_name = lambda: True
        self.page.bound_ip = None
        self.page.frame = Mock()
        self.page.timer = "test"
        self.page.dialogs = []
        self.page.closing = False
        self.addCleanup(self.cleanup_service)

    def cleanup_service(self):
        if self.page.service.server:
            self.page.service.stop()

    def authorize(self):
        service = self.page.service
        server = service.server
        port = server.server_address[1]
        pending = server.pairing.begin()
        server.pairing.decide(pending["id"], pending["code"], True)
        token = server.pairing.claim(pending["id"], pending["secret"])["token"]
        der = service.der
        self.assertTrue(lan.request("127.0.0.1", port, der, "/lan/health", token=token)["ok"])
        return server, port, der, token

    def assert_stopped(self, server, port, der, token):
        self.assertFalse(server.pairing.authorized(token))
        with self.assertRaises((OSError, ValueError)):
            lan.request("127.0.0.1", port, der, "/lan/health", token=token)
        with socket.socket() as sock:
            self.assertNotEqual(sock.connect_ex(("127.0.0.1", port)), 0)

    def test_port_conflict_retry_and_cancel(self):
        with socket.socket() as busy:
            busy.bind(("127.0.0.1", 0))
            busy.listen()
            port = busy.getsockname()[1]
            self.page.port.get.return_value = str(port)
            with patch("remotectl.lan_app.messagebox.askyesno", side_effect=[False, True]):
                self.page.start_share()
                self.assertIsNone(self.page.service.server)
                self.page.discovery.start.assert_not_called()
                self.page.start_share()
            fixture = self.authorize()
            actual = fixture[1]
            self.assertNotIn(actual, (0, port))
            self.page.port.set.assert_called_with(str(actual))
            self.page.discovery.start.assert_called_once_with("127.0.0.1", "TEST", actual)
            self.page.stop_share()
            self.assert_stopped(*fixture)

    def test_discovery_stop_failure_revokes_and_closes(self):
        self.page.service.start("TEST", "127.0.0.1", 0)
        fixture = self.authorize()
        self.page.discovery.stop.side_effect = RuntimeError("TEST")
        self.page.stop_share()
        self.assert_stopped(*fixture)

    def test_registration_failure_rolls_back_started_service(self):
        self.page.restart_discovery = Mock(side_effect=RuntimeError("TEST"))
        observed = []
        start = self.page.service.start
        def capture(*args):
            start(*args)
            observed.append(self.authorize())
        self.page.service.start = capture
        with patch("remotectl.lan_app.messagebox.showerror"):
            self.page.start_share()
        self.assert_stopped(*observed[0])

    def test_close_and_home_cleanup_failures_cannot_skip_stop(self):
        for navigation in ("home", "window"):
            with self.subTest(navigation=navigation):
                self.page.service.start("TEST", "127.0.0.1", 0)
                fixture = self.authorize()
                self.page.discovery.stop.side_effect = RuntimeError("TEST")
                self.page.frame.after_cancel.side_effect = RuntimeError("TEST")
                dialog = Mock()
                dialog.window.winfo_exists.return_value = True
                dialog.close.side_effect = RuntimeError("TEST")
                self.page.dialogs = [dialog]
                self.assertTrue(self.page.close())
                self.assert_stopped(*fixture)
                dialog.window.destroy.assert_called_once()
                self.assertTrue(self.page.close())

    def test_failed_stop_retains_service_and_can_retry(self):
        self.page.service.start("TEST", "127.0.0.1", 0)
        fixture = self.authorize()
        with patch.object(self.page.service, "stop", side_effect=RuntimeError("TEST")):
            self.assertFalse(self.page.close())
            self.assertIsNotNone(self.page.service.server)
            self.assertTrue(fixture[0].pairing.authorized(fixture[3]))
            self.assertIn("无法确认", self.page.status.set.call_args.args[0])
        self.assertTrue(self.page.close())
        self.assert_stopped(*fixture)

    def test_existing_share_discovery_failure_keeps_stop_available(self):
        self.page.service.start("TEST", "127.0.0.1", 0)
        fixture = self.authorize()
        self.page.restart_discovery = Mock(side_effect=RuntimeError("TEST"))
        with patch("remotectl.lan_app.messagebox.showerror"):
            self.page.toggle_discovery()
        self.assertIn("仍在监听", self.page.status.set.call_args.args[0])
        self.assertTrue(lan.request("127.0.0.1", fixture[1], fixture[2],
                                    "/lan/health", token=fixture[3])["ok"])
        self.assertTrue(self.page.stop_share())
        self.assert_stopped(*fixture)

    def test_partial_registration_resources_closed_and_manual_retry(self):
        zc = Mock()
        zc.register_service.side_effect = RuntimeError("TEST")
        module = SimpleNamespace(Zeroconf=Mock(return_value=zc), ServiceInfo=Mock(),
                                 ServiceBrowser=Mock(), IPVersion=SimpleNamespace(V4Only=4))
        self.page.discovery = Discovery()
        observed = []
        start = self.page.service.start
        def capture(*args):
            start(*args)
            observed.append(self.authorize())
        self.page.service.start = capture
        self.page.restart_discovery = LanPage.restart_discovery.__get__(self.page)
        with patch.dict("sys.modules", {"zeroconf": module}), \
             patch("remotectl.core.lan_discovery.private_ip", side_effect=lambda x: x), \
             patch("remotectl.lan_app.messagebox.showerror"):
            self.page.start_share()
        self.assert_stopped(*observed[0])
        zc.unregister_service.assert_called_once()
        zc.close.assert_called_once()
        self.page.discover.get.return_value = False
        self.page.service.start = start
        self.page.start_share()
        fixture = self.authorize()
        self.assertTrue(self.page.stop_share())
        self.assert_stopped(*fixture)
