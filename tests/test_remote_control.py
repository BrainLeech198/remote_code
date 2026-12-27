"""Tests for locally approved, session-scoped desktop control."""

import base64
import asyncio
import os
import shutil
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from remotectl.agent import remote_control
from remotectl.agent.lan import Pairing, Server
from remotectl.core import lan
from remotectl.controller.mcp_server import tools
from remotectl.lan_app import LanPage


class FakeProvider:
    platform = "windows"

    def __init__(self):
        self.clicks = []
        self.keys = []
        self.text = []

    def resolution(self):
        return {"x": 0, "y": 0, "width": 1600, "height": 900}

    def screen(self, max_width=None):
        return {"mime": "image/jpeg", "width": 800, "height": 450,
                "base64": base64.b64encode(b"jpeg-test-image").decode("ascii")}

    def click(self, x, y, count=1):
        self.clicks.append((x, y, count))
        return {"x": x, "y": y, "clicks": count}

    def key(self, keys):
        self.keys.append(keys)
        return {"sendkeys": keys}

    def type_text(self, text):
        self.text.append(text)
        return {"characters": len(text)}


def _paired(remote_control_enabled=True):
    pairing = Pairing()
    request = pairing.begin("test controller")
    pairing.decide(request["id"], request["code"], True,
                   remote_control=remote_control_enabled)
    return pairing, pairing.token


class RemoteControlTests(unittest.TestCase):
    def test_local_confirmation_is_required_before_session_grant(self):
        for confirmed in (False, True):
            with self.subTest(confirmed=confirmed):
                pairing = Pairing()
                request = pairing.begin("test controller")
                server = SimpleNamespace(pairing=pairing)
                page = LanPage.__new__(LanPage)
                page.service = SimpleNamespace(server=server)
                page.pending = Mock()
                page.pending.selection.return_value = ("selected",)
                page.refresh_requests = Mock()
                page.pending_requests = {
                    "selected": (server, request["id"], request["code"])}
                page.selected_request = page.pending_requests["selected"]
                page.pairing_scope = Mock()
                page.pairing_scope.get.return_value = "control"
                with patch("remotectl.lan_app.messagebox.askyesno", return_value=confirmed):
                    page.decide(True)
                self.assertEqual(pairing.remote_control, confirmed)

    def test_pairing_requires_the_local_remote_control_grant(self):
        pairing, token = _paired(False)
        with self.assertRaises(remote_control.RemoteControlError) as caught:
            remote_control.execute(pairing, token, {"action": "key", "keys": "ENTER"})
        self.assertEqual(caught.exception.code, "unauthorized")
        self.assertFalse(pairing.remote_control)

    def test_screenshot_click_and_keyboard_actions(self):
        pairing, token = _paired()
        provider = FakeProvider()
        with patch.object(remote_control, "get_provider", return_value=provider):
            screenshot = remote_control.execute(pairing, token, {"action": "screen"})
            click = remote_control.execute(pairing, token, {
                "action": "click", "frame": screenshot["frame"], "x": 400, "y": 225})
            typed = remote_control.execute(pairing, token, {"action": "type", "text": "test input"})
            key = remote_control.execute(pairing, token, {"action": "key", "keys": "CTRL+R"})

        self.assertEqual((screenshot["image_width"], screenshot["image_height"]), (800, 450))
        self.assertEqual((click["x"], click["y"]), (800, 450))
        self.assertEqual(provider.clicks, [(800, 450, 1)])
        self.assertEqual(typed["characters"], 10)
        self.assertEqual(key["sendkeys"], "CTRL+R")

    def test_only_the_latest_screenshot_frame_can_be_clicked(self):
        pairing, token = _paired()
        provider = FakeProvider()
        with patch.object(remote_control, "get_provider", return_value=provider):
            first = remote_control.execute(pairing, token, {"action": "screen"})
            remote_control.execute(pairing, token, {"action": "screen"})
            with self.assertRaises(remote_control.RemoteControlError) as caught:
                remote_control.execute(pairing, token, {
                    "action": "click", "frame": first["frame"], "x": 20, "y": 30})
        self.assertEqual(caught.exception.code, "frame_expired")
        self.assertEqual(provider.clicks, [])

    def test_stop_revokes_tools_and_terminates_active_command(self):
        pairing, token = _paired()

        class Process:
            terminated = False

            def poll(self):
                return None

            def terminate(self):
                self.terminated = True

        process = Process()
        pairing.active_commands.add(process)
        pairing.stop_remote_control()
        self.assertTrue(process.terminated)
        self.assertIsNone(pairing.screen_frame)
        with self.assertRaises(remote_control.RemoteControlError) as caught:
            remote_control.execute(pairing, token, {"action": "screen"})
        self.assertEqual(caught.exception.code, "unauthorized")

    def test_lan_route_requires_the_local_grant_and_maps_screenshot_click(self):
        der, key = lan.certificate("127.0.0.1")
        server = Server(("127.0.0.1", 0), lan.server_context(der, key))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.stop(), thread.join(5)))
        port = server.server_address[1]
        pending = lan.request("127.0.0.1", port, der, "/lan/pair", {"display_name": "test"})
        server.pairing.decide(pending["id"], pending["code"], True, remote_control=True)
        token = lan.request("127.0.0.1", port, der, "/lan/claim",
                            {"id": pending["id"], "secret": pending["secret"]})["token"]
        with self.assertRaises(ValueError):
            lan.request("127.0.0.1", port, der, "/lan/remote-control",
                        {"action": "screen"})
        provider = FakeProvider()
        with patch.object(remote_control, "get_provider", return_value=provider):
            screenshot = lan.request("127.0.0.1", port, der, "/lan/remote-control",
                                     {"action": "screen"}, token)
            click = lan.request("127.0.0.1", port, der, "/lan/remote-control",
                                {"action": "click", "frame": screenshot["frame"],
                                 "x": 100, "y": 50}, token)
        self.assertEqual((click["x"], click["y"]), (200, 100))
        server.pairing.stop_remote_control()
        with self.assertRaises(ValueError):
            lan.request("127.0.0.1", port, der, "/lan/remote-control",
                        {"action": "key", "keys": "ENTER"}, token)

    def test_mcp_tools_return_command_data_and_screenshot_image(self):
        command_result = {"command": "Write-Output ok", "cwd": None, "exit_code": 0,
                          "stdout": "ok\n", "stderr": "", "timed_out": False,
                          "truncated": False, "elapsed_seconds": 0.01}
        with patch.object(tools, "_remote_control_request", return_value=command_result):
            result = asyncio.run(tools.call(
                "session", "remote_exec", {"command": "Write-Output ok"}, lan_mode=True))
        self.assertFalse(result.is_error)
        self.assertEqual(result.structured_content["data"]["exit_code"], 0)

        image_data = base64.b64encode(b"jpeg-test-image").decode("ascii")
        screenshot_result = {"frame": "a" * 24, "at": 12.0, "image_width": 800,
                             "image_height": 450, "screen_x": 0, "screen_y": 0,
                             "screen_width": 1600, "screen_height": 900,
                             "mime": "image/jpeg", "base64": image_data}
        with patch.object(tools, "_remote_control_request", return_value=screenshot_result):
            result = asyncio.run(tools.call(
                "session", "remote_screenshot", {}, lan_mode=True))
        self.assertFalse(result.is_error)
        self.assertEqual(result.structured_content["data"]["frame"], "a" * 24)
        self.assertEqual(result.content[-1].type, "image")

    @unittest.skipUnless(os.name == "nt" and shutil.which("powershell.exe"),
                         "requires Windows PowerShell")
    def test_command_returns_stdout_stderr_and_exit_code(self):
        pairing, token = _paired()
        result = remote_control.execute(pairing, token, {
            "action": "exec",
            "command": "[Console]::WriteLine('stdout-marker'); "
                       "[Console]::Error.WriteLine('stderr-marker'); exit 7"})
        self.assertEqual(result["exit_code"], 7)
        self.assertIn("stdout-marker", result["stdout"])
        self.assertIn("stderr-marker", result["stderr"])


if __name__ == "__main__":
    unittest.main()
