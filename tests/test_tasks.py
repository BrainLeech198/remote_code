import base64
import os
import threading
import time
import unittest
from unittest.mock import patch

from remotectl.agent.lan import Server
from remotectl.controller.mcp_server import tasks
from remotectl.core import lan


class TaskTests(unittest.TestCase):
    def setUp(self):
        der, key = lan.certificate("127.0.0.1")
        self.server = server = Server(("127.0.0.1", 0), lan.server_context(der, key))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.stop)
        pair = server.pairing
        pending = pair.begin("fixture")
        pair.decide(pending["id"], pending["code"], True, remote_control=True)
        token = pair.claim(pending["id"], pending["secret"])["token"]
        self.record = dict(ip="127.0.0.1", port=server.server_address[1],
                           token=token, der=base64.b64encode(der).decode())
        self.ident = "a"*24

    def call(self, name, **args):
        return tasks.call(self.record, "remote_"+name, args, self.ident)

    def test_ack_loss_and_concurrent_duplicate(self):
        original = lan.request
        started, release = threading.Event(), threading.Event()
        requests = []

        def lost(*args, **kwargs):
            reply = original(*args, **kwargs)
            requests.append(args[4]["op"])
            if len(requests) == 1:
                raise ConnectionResetError()
            return reply

        def simulate(*args, **kwargs):
            started.set()
            release.wait(5)
            return {"exit_code": 0, "stdout": "x"*5000, "stderr": ""}

        with patch.object(lan, "request", side_effect=lost), patch(
                "remotectl.agent.remote_control._exec", side_effect=simulate) as execute:
            result = self.call("exec_async", command="fixture")
            self.assertEqual(result["task_id"], self.ident)
            self.assertEqual(requests, ["submit", "status"])
            self.assertTrue(started.wait(2))
            self.assertTrue(self.call("exec_async", command="fixture")["duplicate"])
            with self.assertRaisesRegex(lan.LanRequestError, "request_conflict"):
                self.call("exec_async", command="other")
            release.set()
            done = self.call("exec", command="fixture")
            self.assertEqual(done["stdout"], "x"*5000)
            self.assertEqual(execute.call_count, 1)
            self.assertEqual(self.call("list_tasks")["tasks"][0]["state"], "completed")
            self.server.pairing.stop_remote_control()
            with self.assertRaises(lan.LanRequestError):
                self.call("task_output", task_id=self.ident)

    @unittest.skipUnless(os.name == "nt", "PowerShell")
    def test_cancel_and_query_real_process(self):
        self.call("exec_async", command="Write-Output ready; Start-Sleep -Seconds 20")
        pair = self.server.pairing
        end = time.monotonic()+4
        while not pair.active_commands and time.monotonic()<end:
            time.sleep(.05)
        self.assertTrue(pair.active_commands)
        from remotectl.controller.mcp_server.dynamic import status
        self.assertEqual(status(self.record | {"expires":pair.expires})["metrics"]["active_tasks"], 1)
        while time.monotonic() < end:
            page = self.call("task_output", task_id=self.ident)
            if "ready" in page["stdout"]:
                break
            time.sleep(.05)
        self.assertEqual(page["state"], "running")
        self.assertIn("ready", page["stdout"])
        self.call("cancel_task", task_id=self.ident)
        while time.monotonic()<end:
            if self.call("task_status", task_id=self.ident)["state"] == "cancelled":
                break
            time.sleep(.05)
        self.assertEqual(self.call("task_status", task_id=self.ident)["state"], "cancelled")
        self.assertFalse(pair.active_commands)
        self.assertEqual(status(self.record | {"expires":pair.expires})["metrics"]["active_tasks"], 0)

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell fixture")
    def test_diagnose_fix_and_revoke(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project/"startup.log").write_text("startup failed: mode=broken", encoding="ascii")
            (project/"mode.txt").write_text("broken", encoding="ascii")
            result = self.call("exec", cwd=tmp, command="Get-Content -LiteralPath ./startup.log")
            self.assertIn("mode=broken", result["stdout"])
            self.ident = "b"*24
            result = self.call("exec", cwd=tmp, command="Set-Content -LiteralPath ./mode.txt -Value ready -Encoding ascii")
            self.assertEqual(result["exit_code"], 0)
            self.ident = "c"*24
            result = self.call("exec", cwd=tmp, command="if ((Get-Content ./mode.txt) -ne 'ready') {exit 1}")
            self.assertEqual(result["exit_code"], 0)
            pair = self.server.pairing
            pair.restrict_to_view(self.record["token"])
            self.ident = "d"*24
            with self.assertRaises(lan.LanRequestError):
                self.call("exec", cwd=tmp, command="Set-Content ./mode.txt denied")
            self.assertEqual((project/"mode.txt").read_text().strip(), "ready")
            pair.revoke()
            with self.assertRaises(lan.LanRequestError):
                self.call("list_tasks")
