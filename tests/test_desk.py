"""Desktop smoke checks with temporary state, simulated adapters and loopback TLS."""
import base64
import gc
import json
import os
from pathlib import Path
import tempfile
import threading
import tkinter as tk
import unittest
from unittest.mock import patch

from remotectl.agent.lan import Server
from remotectl.controller.diagnostics import inspect_target
from remotectl.core import lan
from remotectl.desk import load_settings, save_settings, DEFAULTS
from remotectl.lan_app import LanPage


class DeskTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(Path, "home", return_value=root))
        self.enterContext(patch.dict(os.environ, {"CODEX_HOME": str(root)}))
        self.enterContext(patch.object(lan, "interfaces", return_value=[
            ("VMware", "10.0.0.2"), ("Ethernet", "192.168.0.3")]))

    def test_preferences(self):
        save_settings({**DEFAULTS, "theme":"深色", "port":0, "heartbeat":5})
        values = load_settings()
        self.assertEqual((values["port"], values["theme"], values["heartbeat"]), (0,"深色",5))
        with self.assertRaises(ValueError):
            save_settings({**DEFAULTS, "port":70000})
        self.assertEqual(load_settings()["port"], 0)

    def test_layout_and_browse_independent_of_sharing(self):
        self.addCleanup(gc.collect)
        root = tk.Tk()
        root.geometry("1100x620+5000+5000")
        self.addCleanup(root.destroy)
        root.tk.call("tk", "scaling", 2)
        page = LanPage(root)
        self.addCleanup(page.close)
        page.frame.pack(fill="both", expand=True)
        root.update()
        self.assertEqual(page.selected_interface(), ("Ethernet","192.168.0.3"))
        page.search.set(True)
        with patch.object(page.discovery,"start") as start:
            page.toggle_discovery()
            start.assert_called_once_with("192.168.0.3", "我的电脑", None, browse=True)
        self.assertIsNone(page.service.server)
        from remotectl.desk import theme
        for dpi in (96, 120, 144):
            root.tk.call("tk", "scaling", dpi / 72)
            theme(root, "深色" if dpi == 120 else "浅色")
            for w, h in ((1366,768), (1920,1080), (2560,1440)):
                root.maxsize(w,h)
                root.geometry(f"{w-40}x{h-95}+5000+5000")
                root.update()
                for key in page.tabs.tabs():
                    page.desk.buttons[key].invoke()
                    root.update()
                    view = root.nametowidget(key)
                    self.assertEqual(page.tabs.select(), key)
                    self.assertGreaterEqual(view.winfo_width(), view.winfo_reqwidth(), key)
                    self.assertGreaterEqual(view.winfo_height(), view.winfo_reqheight(), key)
                    self.assertTrue(page.desk.buttons[key].winfo_ismapped(), key)
                    self.assertGreater(page.desk.buttons[key].winfo_height(), 20)
                    self.assertTrue(page.pause_button.winfo_ismapped())

    def test_emergency_revokes_before_ui_event(self):
        from remotectl.local_controls import LocalControls
        from unittest.mock import Mock
        import queue
        controls = LocalControls.__new__(LocalControls)
        page = Mock()
        controls.page = lambda: page
        controls.events = queue.SimpleQueue()
        server = page.service.server
        server.pairing.revoke.side_effect = lambda: self.assertTrue(controls.events.empty())
        controls.emergency()
        server.pairing.revoke.assert_called_once()
        self.assertEqual(controls.events.get_nowait(), ("stop", server))

    @unittest.skipUnless(os.name=="nt","DPAPI")
    def test_diagnostics_discloses_route_only_locally(self):
        with patch("socket.create_connection") as connect:
            check, route = inspect_target(None)
            connect.assert_not_called()
            self.assertFalse(route)
        der, key = lan.certificate("127.0.0.1")
        server = Server(("127.0.0.1", 0),lan.server_context(der,key))
        worker = threading.Thread(target=server.serve_forever,daemon=True)
        worker.start()
        self.addCleanup(worker.join,5)
        self.addCleanup(server.stop)
        pair = server.pairing
        pending = pair.begin()
        pair.decide(pending["id"],pending["code"],True)
        pair.claim(pending["id"],pending["secret"])
        record = dict(ip="127.0.0.1",port=server.server_address[1],token=pair.token,
                      der=base64.b64encode(der).decode(),expires=pair.expires)
        with patch.object(lan,"private_ip",side_effect=lambda ip:ip):
            lan.save_record("fixture-private",record)
            report, route = inspect_target("fixture-private")
            self.assertIn("127.0.0.1",route)
            self.assertEqual(report["远程会话"],"已认证")
            self.assertEqual(report["远程授权"],"状态")
            for field in ("127.0.0.1", "fixture-private", pair.token,record["der"]):
                self.assertNotIn(field,json.dumps(report))
            record["der"] = base64.b64encode(lan.certificate("127.0.0.1")[0]).decode()
            lan.save_record("fixture-private",record)
            report, route = inspect_target("fixture-private")
            self.assertIn("未通过",report["TLS 握手和证书"])
            self.assertNotIn("远程会话",report)
