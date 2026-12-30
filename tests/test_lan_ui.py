"""Synthetic discovery and LAN desktop contract tests. No multicast is sent."""

import gc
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

    def test_desktop_request_list_over_loopback_tls(self):
        import tkinter as tk
        from remotectl.lan_app import LanPage

        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        root.withdraw()
        # Release Tk reference cycles on the UI thread before the next TLS worker starts.
        self.addCleanup(gc.collect)
        self.addCleanup(root.destroy)
        with patch.object(lan, "interfaces", return_value=[]):
            page = LanPage(root)
        page.frame.after_cancel(page.timer)
        der, key = lan.certificate("127.0.0.1")
        server = Server(("127.0.0.1", 0), lan.server_context(der, key))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.stop)
        page.service.server = server

        def send(path, payload=None, token=None):
            return lan.request(*server.server_address, der, "/lan/" + path, payload, token)

        def claim(request):
            return send("claim", {k: request[k] for k in ("id", "secret")})

        first = send("pair", {"display_name": "Desk"})
        second = send("pair", {"display_name": "Desk"})
        page.refresh_requests()
        self.assertEqual(len(page.pending.get_children()), 2)
        self.assertIn("2", page.tabs.tab(page.sharing, "text"))
        self.assertFalse(page.pending.selection())
        self.assertTrue(all(b.instate(["disabled"]) for b in page.decision_buttons))
        self.assertEqual(page.pending.set(first["id"], "code"), first["code"])
        page.pending.selection_set(first["id"])
        page.refresh_requests()
        page.scope_buttons[1].invoke()
        self.assertEqual(page.pairing_scope.get(), "control")
        page.decision_buttons[1].invoke()
        self.assertEqual(claim(first)["state"], "rejected")
        self.assertEqual(page.pending.selection(), (second["id"],))
        self.assertEqual(page.pairing_scope.get(), "status")
        self.assertEqual(claim(second)["state"], "pending")

        page.scope_buttons[1].invoke()
        last = send("pair", {"display_name": "Desk"})

        def expire_request(*args):
            with server.pairing.lock:
                server.pairing.pending[second["id"]]["expires"] = 0
            page.refresh_requests()
            return True

        with patch("remotectl.lan_app.messagebox.askyesno", side_effect=expire_request), \
                patch("remotectl.lan_app.messagebox.showinfo") as notice:
            page.decision_buttons[0].invoke()
            notice.assert_called_once()
        self.assertFalse(server.pairing.remote_control)
        self.assertEqual(page.pending.selection(), (last["id"],))
        self.assertEqual(page.pairing_scope.get(), "status")
        self.assertEqual(claim(last)["state"], "pending")
        page.decision_buttons[0].invoke()
        token = claim(last)["token"]
        self.assertFalse(server.pairing.remote_control)
        self.assertFalse(page.pending.get_children())
        self.assertIn("data", send("health", token=token))
        send("revoke", token=token)
        with self.assertRaises(ValueError):
            send("health", token=token)
        page.service.thread = thread
        page.tick()
        page.frame.after_cancel(page.timer)
        self.assertIsNone(page.service.server)
        self.assertEqual(server.socket.fileno(), -1)
        self.assertFalse(thread.is_alive())
        self.assertIn("已断开", page.status.get())

    def test_manual_address_and_duplicate_pair_dialog(self):
        from remotectl.lan_app import LanPage
        page = LanPage.__new__(LanPage)
        page.frame = Mock()
        page.open_pair = Mock()
        with patch("remotectl.lan_app.simpledialog.askstring",
                   side_effect=[" 192.168.1.2 ", "10.0.0.3:9000", "10.0.0.3:65536", "8.8.8.8"]), \
                patch("remotectl.lan_app.messagebox.showerror") as error:
            page.manual()
            page.open_pair.assert_called_once_with("192.168.1.2", 8765)
            page.manual()
            page.open_pair.assert_called_with("10.0.0.3", 9000)
            page.manual()
            page.manual()
            self.assertEqual(page.open_pair.call_count, 2)
            self.assertEqual(error.call_count, 2)
        page.name = Mock()
        page.name.get.return_value = "Desk"
        dialog = Mock(target=("10.0.0.3", 9000), timer="timer")
        page.dialogs = [dialog]
        with patch("remotectl.lan_app.PairDialog") as create:
            LanPage.open_pair(page, "10.0.0.3", 9000)
            create.assert_not_called()
            dialog.window.lift.assert_called_once()

    def test_closed_pair_dialog_keeps_session_until_disconnect(self):
        import tkinter as tk
        from remotectl.lan_app import LanPage
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        root.withdraw()
        # Release Tk reference cycles on the UI thread before the next TLS worker starts.
        self.addCleanup(gc.collect)
        self.addCleanup(root.destroy)
        with patch.object(lan, "interfaces", return_value=[]):
            page = LanPage(root)
        page.frame.after_cancel(page.timer)
        self.addCleanup(page.desk.close)
        with patch.object(page.desk, "open_workspace") as workspace, patch.object(page.desk, "remember"):
            for name in ("first", "second"):
                page.remember_session(SimpleNamespace(target=("10.0.0.2", 8765), session_name=name,
                                      controller=SimpleNamespace(granted_control=name == "second")))
            workspace.assert_called_once_with()
        with patch("remotectl.lan_app.connect_codex") as connect, \
                patch("remotectl.lan_app.simpledialog.askstring") as prompt, \
                patch.object(Controller, "disconnect") as disconnect:
            page.reconnect_codex.invoke()
            connect.assert_called_once_with(page.frame, "second")
            page.disconnect()
            disconnect.assert_called_once_with("second")
            prompt.assert_not_called()
            self.assertEqual(list(page.sessions.values()), ["first"])
            self.assertFalse(page.session_picker.get())
            self.assertTrue(page.reconnect_codex.instate(["disabled"]))
