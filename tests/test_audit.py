"""Audit tests use loopback TLS and synthetic input only."""
import os
import json
import threading
import time
import unittest
from unittest.mock import patch

from remotectl.agent.audit import Journal, clean, describe
from remotectl.agent.lan import Pairing, Server
from remotectl.audit_view import grouped, select
from remotectl.core import lan


class AuditTests(unittest.TestCase):
    def test_private_content_is_not_serialized(self):
        for field in ("password", "Authorization", "api-key", "token", "Cookie", "secret"):
            self.assertNotIn("canary", clean(f"echo {field}=canary"))
        self.assertNotIn("A" * 100, clean("echo " + "A" * 100))
        for payload in ({"action": "type", "text": "canary"},
                        {"action": "key", "keys": "canary"},
                        {"action": "screen", "base64": "canary"}):
            self.assertNotIn("canary", str(describe("/lan/remote-control", payload)))
        self.assertNotIn("canary", str(describe("/lan/file", {"text": "canary"})))

    def test_display_summary_and_details(self):
        from remotectl.audit_view import describe_row, summary_text
        row = describe("/lan/remote-control", {"action":"exec", "command":"echo token=canary"})
        row.update(state="成功", exit_code=0, history=["已接收","成功"])
        self.assertNotIn("canary", summary_text(row) + describe_row(row))
        self.assertIn("退出码  0", describe_row(row))
        self.assertIn("已接收 → 成功", describe_row(row))
        self.assertEqual(summary_text({"path":"demo.txt"}), "demo.txt")

    def test_groups_filters_retention(self):
        pairing = Pairing()
        journal = Journal(4)
        with patch("remotectl.agent.audit.time.time", return_value=123):
            for kind in ["旧事件", "健康检查", "执行命令", "健康检查", "执行命令"]:
                ident = journal.begin(pairing, "desk", kind)
                journal.finish(ident, 200, {}, 10, 2)
        rows = journal.snapshot()
        self.assertEqual(journal.evicted, 1)
        self.assertEqual(len(grouped(rows)), 3)
        self.assertEqual(len(list(select(rows, "DESK 成功", "高风险", 100))), 2)
        self.assertFalse(list(select(rows, "", "全部", 124)))

    def test_live_command_and_denial_over_tls(self):
        der, key = lan.certificate("127.0.0.1")
        server = Server(("127.0.0.1", 0), lan.server_context(der, key))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.stop)
        pairing = server.pairing
        request = pairing.begin("desk")
        pairing.decide(request["id"], request["code"], True, remote_control=True)
        pairing.claim(request["id"], request["secret"])
        started, resume = threading.Event(), threading.Event()

        def execute(*args):
            started.set()
            resume.wait(4)
            return {"exit_code": 1, "stdout": "private-content", "stderr": "private-error"}

        def send(token, command):
            return lan.request(*server.server_address, der, "/lan/remote-control",
                               {"action": "exec", "command": command}, token)

        with patch("remotectl.agent.lan.remote_control.execute", side_effect=execute):
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor() as pool:
                future = pool.submit(send, pairing.token, "Get-Date")
                self.assertTrue(started.wait(3))
                self.assertEqual(pairing.journal.snapshot()[0]["state"], "正在执行")
                resume.set()
                self.assertEqual(future.result(5)["exit_code"], 1)
        with self.assertRaises(lan.LanRequestError):
            send("invalid", "untrusted-command")
        end = time.monotonic() + 2
        while pairing.journal.snapshot()[0]["finished"] is None and time.monotonic() < end:
            time.sleep(.01)
        rows = pairing.journal.snapshot()
        self.assertEqual(rows[0]["state"], "已拒绝")
        self.assertEqual(rows[1]["state"], "失败")
        self.assertEqual(rows[1]["detail"], "Get-Date")
        self.assertEqual(rows[1]["exit_code"], 1)
        self.assertGreater(rows[1]["sent"], 0)
        for forbidden in ("private-content", "private-error", pairing.token, "untrusted-command"):
            self.assertNotIn(forbidden, json.dumps(rows))

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI")
    def test_archive_roundtrip_and_clear(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from remotectl.agent.audit_store import DesktopJournal
        with TemporaryDirectory() as folder:
            path = Path(folder) / "audit.db"
            journal = DesktopJournal(path)
            journal.configure(2, 1)
            ident = journal.begin(Pairing(), "desktop-private")
            journal.finish(ident, 200, {}, 2, 2)
            journal.close()
            self.assertFalse(journal.warning)
            self.assertNotIn(b"desktop-private", path.read_bytes())
            journal = DesktopJournal(path)
            journal.close()
            self.assertEqual(journal.snapshot()[0]["source"], "desktop-private")
            self.assertEqual((journal.days, journal.megabytes), (2, 1))
            journal = DesktopJournal(path)
            journal.clear()
            journal.close()
            self.assertEqual(journal.snapshot(), [])
            journal = DesktopJournal(path)
            journal.close()
            self.assertEqual(journal.snapshot(), [])
