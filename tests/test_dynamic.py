"""The same stdio process sees new opt-ins but never follows an alias change."""
import asyncio
import base64
import os
from pathlib import Path
import statistics
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from remotectl.agent.lan import Server
from remotectl.core import lan, mcp_sessions


@unittest.skipUnless(os.name == "nt", "Windows DPAPI")
class SessionTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.enterContext(patch.object(lan, "private_ip", side_effect=lambda x: x))

    def target(self, name, control=False):
        der, key = lan.certificate("127.0.0.1")
        server = Server(("127.0.0.1", 0), lan.server_context(der, key))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.stop)
        pair = server.pairing
        pending = pair.begin("tester")
        pair.decide(pending["id"], pending["code"], True, remote_control=control)
        pair.claim(pending["id"], pending["secret"])
        record = dict(ip="127.0.0.1", port=server.server_address[1],
                      der=base64.b64encode(der).decode(), token=pair.token, expires=pair.expires)
        lan.save_record(name, record)
        return server, record

    def test_replacement_between_resolution_and_use(self):
        _, record = self.target("first")
        ref, _ = mcp_sessions.bind("first")
        mcp_sessions.enroll(ref)
        captured, _ = mcp_sessions.resolve(ref.session_id)
        lan.save_record("first", record)
        with self.assertRaises(ValueError):
            lan.load_record(captured)
        self.assertFalse(mcp_sessions.catalog())

    def test_dynamic_stdio(self):
        from mcp import Client, StdioServerParameters
        first, a = self.target("first", control=True)
        second, b = self.target("second")
        code = ("from remotectl.core import lan; lan.private_ip=lambda x:x; "
                "from remotectl.__main__ import main; main(['mcp', '--sessions'])")
        params = StdioServerParameters(command=sys.executable, args=["-B", "-c", code],
                                       env=dict(os.environ, USERPROFILE=str(self.home), HOME=str(self.home)),
                                       cwd=Path(__file__).resolve().parents[1])

        async def exercise():
            async with Client(params) as client:
                async def call(tool, **args):
                    result = await client.call_tool(tool, args)
                    for secret in (a["token"], b["token"], a["der"], b["der"]):
                        self.assertNotIn(secret, result.model_dump_json())
                    return result.structured_content

                schemas = {t.name: t.input_schema for t in (await client.list_tools()).tools}
                self.assertIn("session_id", schemas["remote_exec"]["required"])
                self.assertEqual((await call("remote_list_sessions"))["data"], [])
                ref, _ = mcp_sessions.bind("first")
                mcp_sessions.enroll(ref)
                items = (await call("remote_list_devices"))["data"]
                self.assertEqual(len(items), 1)
                self.assertEqual(items[0]["session_id"], ref.session_id)
                self.assertFalse((await call("remote_health"))["ok"])
                self.assertTrue((await call("remote_health", session_id=ref.session_id))["ok"])
                task = await call("remote_exec_async", session_id=ref.session_id,
                                  command="Write-Output fixture", request_id="d"*24)
                self.assertTrue(task["ok"], task)
                cached = await call("remote_exec", session_id=ref.session_id,
                                    command="Write-Output fixture", request_id="d"*24)
                self.assertEqual(cached["data"]["stdout"].strip(), "fixture")
                self.assertEqual(cached["data"]["exit_code"], 0)
                self.assertEqual(len(first.pairing.jobs), 1)
                history = await call("remote_operation_history", session_id=ref.session_id)
                self.assertNotIn("fixture", str(history))
                self.assertTrue(history["data"])
                entry = await call("remote_operation_status", session_id=ref.session_id, request_id="d"*24)
                self.assertEqual(entry["data"][0]["kind"], "执行命令")
                self.assertNotIn("detail", entry["data"][0])
                from remotectl.agent.transfer import Folder
                left, right = self.home / "local", self.home / "remote"
                left.mkdir()
                right.mkdir()
                source = Folder(left, writable=True)
                target = Folder(right, writable=True)
                self.addCleanup(source.close)
                self.addCleanup(target.close)
                first.pairing.share_folder(target)
                (left / "fixture.bin").write_bytes(b"body-must-not-enter-context" * 50000)
                request = dict(session_id=ref.session_id, path="fixture.bin", destination="copy.bin")
                self.assertFalse((await call("remote_upload_file", **request))["ok"])
                mcp_sessions.folder_access(ref, source, target.grant)
                upload = await call("remote_upload_file", **request)
                self.assertTrue(upload["ok"], upload)
                for _ in range(100):
                    progress = await call("remote_transfer_status", session_id=ref.session_id,
                                          transfer_id=upload["data"]["transfer_id"])
                    self.assertNotIn("body-must-not-enter-context", str(progress))
                    if progress["data"]["result"] or progress["data"]["error_code"]:
                        break
                    await asyncio.sleep(.05)
                self.assertEqual(progress["data"]["state"], "完成", progress)
                self.assertEqual((right / "copy.bin").read_bytes(), (left / "fixture.bin").read_bytes())
                same = await call("remote_compare_files", session_id=ref.session_id,
                                  path="copy.bin", destination="fixture.bin")
                self.assertTrue(same["data"]["equal"])
                mcp_sessions.folder_access(ref)
                self.assertFalse((await call("remote_upload_file", **request))["ok"])
                other, _ = mcp_sessions.bind("second")
                mcp_sessions.enroll(other)
                items = (await call("remote_list_sessions"))["data"]
                self.assertEqual(len(items), 2)
                self.assertTrue(items[0]["selected"])
                self.assertEqual(items[0]["session_id"], other.session_id)
                permissions = await call("remote_get_permissions", session_id=other.session_id)
                self.assertFalse(permissions["data"]["permissions"]["shell"])
                second.pairing.revoke()
                denied = await call("remote_connection_status", session_id=other.session_id)
                self.assertEqual(denied["error"]["code"], "PERMISSION_DENIED")
                lan.remove_record("second")
                remaining = (await call("remote_list_sessions"))["data"]
                self.assertFalse(remaining[0]["selected"])
                self.assertFalse((await call("remote_health", session_id=other.session_id))["ok"])
                latencies = []
                for _ in range(100):
                    start = time.monotonic()
                    self.assertTrue((await call("remote_health", session_id=ref.session_id))["ok"])
                    latencies.append(1000*(time.monotonic()-start))
                print(f"loopback MCP health 100/100 mean={statistics.mean(latencies):.2f} ms "
                      f"p95={sorted(latencies)[94]:.2f} ms")
                self.assertEqual(sum(r["kind"] == "健康检查" for r in first.pairing.journal.snapshot()), 101)
                lan.save_record("first", b)
                stale = await call("remote_health", session_id=ref.session_id)
                self.assertEqual(stale["error"]["code"], "MCP_CONFIG_OUTDATED")
                self.assertFalse(any(r["kind"] == "健康检查" for r in second.pairing.journal.snapshot()))
        asyncio.run(asyncio.wait_for(exercise(), 90))
