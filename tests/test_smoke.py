"""无外部依赖的烟雾测试：信封、命令总线、被控端服务与控制端客户端。"""

import json
import os
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from remotectl.agent.server import create_server  # noqa: E402
from remotectl.controller.client import RemoteClient  # noqa: E402
from remotectl.core import envelope, manifest  # noqa: E402
from remotectl.core.bus import dispatch  # noqa: E402


class TestEnvelope(unittest.TestCase):
    def test_success_and_failure(self):
        ok = envelope.success({"a": 1}, action="health")
        self.assertTrue(ok["ok"])
        self.assertEqual(ok["data"], {"a": 1})
        bad = envelope.failure("bad_request", "oops")
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["error_code"], "bad_request")


class TestManifest(unittest.TestCase):
    def test_manifest_shape(self):
        data = manifest.build("windows")
        self.assertEqual(data["schema_version"], "1.0")
        names = {item["name"] for item in data["actions"]}
        self.assertIn("exec", names)
        self.assertIn("click", names)
        self.assertIn("click", data["supported"])


class TestBus(unittest.TestCase):
    def test_unknown_action(self):
        result = dispatch("does-not-exist")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "not_found")

    def test_bad_parameter(self):
        result = dispatch("click", {"x": "oops", "y": 1})
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "bad_request")

    def test_batch_partial_failure(self):
        result = dispatch("batch", {"actions": [
            {"action": "health"},
            {"action": "unknown"},
        ]})
        self.assertTrue(result["ok"])
        self.assertTrue(result["data"]["results"][0]["ok"])
        self.assertFalse(result["data"]["results"][1]["ok"])


class TestServerClient(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = create_server(port=0, token="test-token")
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_health(self):
        client = RemoteClient("http://127.0.0.1:%d" % self.port, "test-token")
        result = client.call("health")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["action"], "health")

    def test_wrong_token(self):
        client = RemoteClient("http://127.0.0.1:%d" % self.port, "wrong-token")
        result = client.call("health")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "unauthorized")

    def test_manifest_is_public(self):
        import urllib.request
        with urllib.request.urlopen(
            "http://127.0.0.1:%d/manifest" % self.port, timeout=5
        ) as response:
            payload = json.loads(response.read().decode("utf-8"))
        self.assertTrue(payload["ok"])
        self.assertIn("actions", payload["data"])


class TestAuthorization(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = create_server(port=0, token="auth-token")
        cls.url = "http://127.0.0.1:%d" % cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_pair_and_high_risk_approval(self):
        from remotectl.controller.client import RemoteClient, pair_status, request_pair
        started = request_pair(self.url, client_id="test-client", label="test")
        self.assertTrue(started["ok"], started)
        request_id = started["data"]["request_id"]
        code = started["data"]["code"]

        wrong = "000000" if code != "000000" else "111111"
        ok, _ = self.server.auth.decide_pair(request_id, wrong, True)
        self.assertFalse(ok)
        ok, status = self.server.auth.decide_pair(request_id, code, True)
        self.assertTrue(ok)
        self.assertEqual(status, "approved")

        approved = pair_status(self.url, request_id)
        token = approved["data"]["token"]
        self.assertTrue(token)
        client = RemoteClient(self.url, token)
        self.assertTrue(client.call("health")["ok"])

        def approve_soon():
            time.sleep(0.3)
            pending = self.server.auth.pending_items()["approvals"]
            if pending:
                self.server.auth.decide_approval(pending[0]["approval_id"], True)

        worker = threading.Thread(target=approve_soon)
        worker.start()
        result = client.call("exec", {"cmd": "echo ok", "timeout": 10})
        worker.join()
        self.assertTrue(result["ok"], result)
        self.assertIn("ok", result["data"]["stdout"])

    def test_decision_endpoints_not_exposed(self):
        """授权决定不得经 HTTP/隧道暴露，否则控制端可自行放行。"""
        import urllib.error
        import urllib.request
        cases = (
            ("/pair/decide", {"request_id": "any", "code": "000000",
                              "approve": True}),
            ("/approval/decide", {"approval_id": "any", "approve": True}),
        )
        for path, body in cases:
            request = urllib.request.Request(
                self.url + path, data=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json"}, method="POST")
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(request, timeout=5)
            self.assertEqual(caught.exception.code, 404, path)


class TestCLI(unittest.TestCase):
    def test_exec_optional_params_are_flags(self):
        from remotectl.__main__ import build_parser
        args = build_parser().parse_args(
            ["exec", "echo hi", "--profile", "e2e"])
        self.assertEqual(args.cmd, ["echo hi"])
        self.assertIsNone(args.cwd)
        self.assertIsNone(args.timeout)

    def test_exec_timeout_accepts_integer(self):
        from remotectl.__main__ import build_parser
        args = build_parser().parse_args(
            ["exec", "echo hi", "--timeout", "15"])
        self.assertEqual(args.timeout, 15)


class TestRuntime(unittest.TestCase):
    def test_start_stop(self):
        from remotectl.agent.runtime import AgentRuntime
        import urllib.request
        runtime = AgentRuntime(port=0, token="runtime-token", use_tunnel=False)
        runtime.start()
        port = runtime.server.server_address[1]
        self.assertEqual(runtime.port, port)
        self.assertGreater(port, 0)
        with urllib.request.urlopen(
            "http://127.0.0.1:%d/ping" % port, timeout=5
        ) as response:
            payload = json.loads(response.read().decode("utf-8"))
        self.assertTrue(payload["ok"])
        self.assertTrue(runtime.is_running())
        runtime.stop()
        self.assertFalse(runtime.is_running())


class TestAgentGUI(unittest.TestCase):
    def test_gui_construct_and_start_stop(self):
        try:
            import tkinter  # noqa: F401
        except ImportError:
            self.skipTest("Tkinter not available in this interpreter")
        from remotectl.agent.gui import AgentGUI
        root = tkinter.Tk()
        root.withdraw()
        try:
            app = AgentGUI(root, port=0, token="gui-token", tunnel=False)
            app.start()
            for _ in range(5):
                root.update_idletasks()
            self.assertTrue(app.runtime.is_running())
            self.assertEqual(app.token_var.get(), "gui-token")

            from remotectl.controller.client import request_pair
            port = app.runtime.server.server_address[1]
            started = request_pair("http://127.0.0.1:%d" % port,
                                   client_id="gui-test", label="gui")
            self.assertTrue(started["ok"], started)
            deadline = time.time() + 2
            while not app.pair_tree.get_children() and time.time() < deadline:
                root.update()
                time.sleep(0.05)
            self.assertEqual(len(app.pair_tree.get_children()), 1)
            app.pair_tree.selection_set(app.pair_tree.get_children()[0])
            app._on_pair_select()
            self.assertEqual(app.pair_code_var.get(), started["data"]["code"])
            app._decide_pair(True)
            root.update()
            self.assertEqual(len(app.pair_tree.get_children()), 0)

            app.stop()
            root.update_idletasks()
            self.assertIsNone(app.runtime)
        finally:
            app.close()
            root.destroy()


class TestControllerGUI(unittest.TestCase):
    def test_construct_and_call(self):
        try:
            import tkinter  # noqa: F401
        except ImportError:
            self.skipTest("Tkinter not available in this interpreter")
        from remotectl.agent.server import create_server
        from remotectl.controller.gui import ControllerGUI
        server = create_server(port=0, token="controller-token")
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        root = tkinter.Tk()
        root.withdraw()
        try:
            app = ControllerGUI(root)
            root.update()
            self.assertIn("health", app.action_combo["values"])
            app.url_var.set("http://127.0.0.1:%d" % port)
            app.token_var.set("controller-token")
            result = app.call_sync("health")
            self.assertTrue(result["ok"], result)
        finally:
            app.close()
            root.destroy()
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
