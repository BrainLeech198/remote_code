"""Consent restrictions exercised through both service and action checks."""
import threading
import time
import unittest
from unittest.mock import Mock, patch

from remotectl.agent import remote_control
from remotectl.agent.lan import Pairing, Server
from remotectl.core import lan


class ConsentTests(unittest.TestCase):
    def approve(self, pair, duration=900):
        pending = pair.begin("A")
        pair.decide(pending["id"], pending["code"], True, True,
                    actions={"screen", "click"}, duration=duration)
        return pair.claim(pending["id"], pending["secret"])["token"]

    def test_expiry_pause_and_no_permission_resurrection(self):
        pair = Pairing()
        token = self.approve(pair)
        self.assertAlmostEqual(pair.expires - time.time(), 900, delta=2)
        self.assertTrue(pair.permits(token, "screen"))
        self.assertFalse(pair.permits(token, "exec"))
        pair.set_paused(True)
        self.assertFalse(pair.permits(token, "screen"))
        pair.stop_remote_control()
        pair.set_paused(False)
        self.assertFalse(pair.permits(token, "screen"))
        pair.expires = time.time() - 1
        with self.assertRaises(ValueError):
            pair.set_paused(False)
        self.assertFalse(pair.authorized(token))

    def test_stale_resolution_is_rejected(self):
        pair = Pairing()
        token = self.approve(pair)
        provider = Mock(platform="windows")
        provider.resolution.return_value = dict(width=1920, height=1080)
        provider.screen.return_value = dict(mime="image/jpeg", width=960, height=540, base64="YWJj")
        with patch.object(remote_control, "get_provider", return_value=provider):
            frame = remote_control.execute(pair, token, {"action": "screen"})["frame"]
            provider.resolution.return_value = dict(width=1600, height=900)
            with self.assertRaisesRegex(remote_control.RemoteControlError, "frame_expired"):
                remote_control.execute(pair, token, dict(action="click", frame=frame, x=1, y=2))
        provider.click.assert_not_called()

    def test_pause_blocks_all_operations_except_status_and_revoke(self):
        der, key = lan.certificate("127.0.0.1")
        server = Server(("127.0.0.1", 0), lan.server_context(der, key))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.stop)
        pair = server.pairing
        token = self.approve(pair)

        def call(path, payload=None):
            return lan.request(*server.server_address, der, "/lan/" + path, payload, token)

        with patch.object(remote_control, "_exec") as execute:
            with self.assertRaises(lan.LanRequestError):
                call("remote-control", {"action": "exec", "command": "never"})
            execute.assert_not_called()
        self.assertTrue(call("status")["permissions"]["screen"])
        pair.set_paused(True)
        self.assertTrue(call("health")["ok"])
        self.assertFalse(call("status")["permissions"]["screen"])
        self.assertFalse(call("heartbeat", {"previous_ms": None})["control"])
        for path in ("file", "remote-control", "project-read", "project-task", "shell-check", "test-window"):
            with self.assertRaisesRegex(lan.LanRequestError, "paused"):
                call(path)
        self.assertTrue(call("revoke")["ok"])
        self.assertFalse(pair.permits(token, "screen"))
